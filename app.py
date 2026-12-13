import ctypes
import math
import os
from pathlib import Path
from queue import Empty
from shutil import copytree
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import tkinter as tk
from tkinter import filedialog, font, messagebox, ttk
import webbrowser

import sounddevice as sd

from app_info import APP_NAME, APP_VERSION, REPOSITORY, REPOSITORY_URL
from audio_catalog import AUDIO_SUFFIXES
from audio_directory import DirectoryWatcher
from audio_library import AudioLibraryWindow
from audio_sources import AudioSources
from device_watch import DeviceWatch, reset_audio_devices
from mixer import Mixer, audio_devices, preview_output_device
from playback import PlaybackController
from preset_grid import PresetGrid
from preset_hotkeys import GlobalHotkeys, Hotkey, HotkeyWindow
from process_activity import VisibleProcessActivity
from process_picker import ProcessPicker
from recycle_bin import recycle_file
from settings import SettingsStore, saved_volume
from system_tray import SystemTray
from ui_theme import THEME_LABELS, set_title_bar_mode, setup_styles, system_prefers_dark
from update_checker import check_for_update_async
from windows_apps import running_audio_apps


WINDOWS_APP_ID = 'ZRY233.ZMixer'
AUTHOR_WEBSITE = 'https://zhangruiyang.top'
RESOURCE_DIRECTORY = Path(__file__).resolve().parent
APP_ICON = RESOURCE_DIRECTORY / 'assets' / 'Z-Mixer.ico'
RUNNING_ICON = APP_ICON.with_name('Z-Mixer-running.ico')
ABOUT_ICON = APP_ICON.with_name('Z-Mixer-about.png')
APP_DIRECTORY = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else RESOURCE_DIRECTORY
SETTINGS = APP_DIRECTORY / 'config.json'
LEGACY_SETTINGS = Path(os.getenv('LOCALAPPDATA') or Path.home()) / 'StreamTool' / 'settings.json'
AUDIO_DIRECTORY = APP_DIRECTORY / 'audio'
CABLE_URL = 'https://vb-audio.com/Cable/'
INPUT_RATES = {'自动': None, '16 kHz': 16000, '32 kHz': 32000, '44.1 kHz': 44100, '48 kHz': 48000, '96 kHz': 96000}
INPUT_CHANNELS = {'自动': None, '单声道': 1, '立体声': 2}
INPUT_FORMATS = {'32 位浮点': 'float32', '16 位整数': 'int16'}
MONITOR_OPTIONS = (('麦克风', 'monitor_mic', True), ('预设音频', 'monitor_clip', True),
                   ('系统音频', 'monitor_system_audio', False))
ALL_SYSTEM_AUDIO = '全部'
SYSTEM_AUDIO_SPINNER = ('│', '╱', '─', '╲')
UPDATE_CHANNELS = {'stable': '正式版', 'beta': 'Beta 版'}


class MixerWindow:
    def __init__(self, root, settings_path=SETTINGS, audio_directory=AUDIO_DIRECTORY):
        self.root = root
        self.settings_path = settings_path
        self.audio_directory = audio_directory
        self.mixer = Mixer()
        self.playback = PlaybackController(self.mixer)
        self.playback_id = None
        self.hotkey_id = None
        self.closed = False
        self.save_id = None
        self.tray = None
        self.monitor_warning = ''
        self.monitor_retry = 0
        self.system_status = ''
        self.audio_source_hint = None
        self.audio_source_hint_job = None
        self.about_window = None
        self.audio_library = None
        self.update_check = None
        self.manual_update_requested = False
        self.presets = []
        self.preset_indices = {}
        self.manual_presets = []
        self.audio_watcher = DirectoryWatcher(audio_directory)
        self.folder_presets = []
        self.folder_presets = self._read_audio_directory()
        self.global_hotkeys = None
        self.hotkey_window = None
        self.active_preset_hotkeys = {}
        self.next_theme_check = monotonic() + 1

        self.settings = SettingsStore(settings_path, LEGACY_SETTINGS if settings_path == SETTINGS else None)
        saved, create_settings = self.settings.load()
        self.auto_check_updates = tk.BooleanVar(root, value=saved.get('auto_check_updates') is not False)
        self.tray_active = saved.get('tray_active') is True
        channel = saved.get('update_channel')
        self.update_channel = channel if channel in ('stable', 'beta') else 'stable'
        theme = saved.get('theme')
        self.theme_mode = theme if isinstance(theme, str) and theme in THEME_LABELS else 'light'
        self.dark_theme = self._prefers_dark()
        paths = saved.get('presets', [])
        if isinstance(paths, list):
            saved_paths = (settings_path.parent / path for path in paths if isinstance(path, str) and path)
            self.manual_presets = list(dict.fromkeys(path for path in saved_paths if not self._is_folder_audio(path)))
        self.preset_hotkeys = {}
        saved_hotkeys = saved.get('preset_hotkeys')
        if isinstance(saved_hotkeys, dict):
            for path, label in saved_hotkeys.items():
                hotkey = Hotkey.parse(label)
                if path and hotkey is not None:
                    self.preset_hotkeys[settings_path.parent / path] = hotkey
        self.mic_volume = tk.DoubleVar(value=saved_volume(saved, 'mic_volume', 100))
        self.clip_volume = tk.DoubleVar(value=saved_volume(saved, 'clip_volume', 65))
        self.normalize_presets = tk.BooleanVar(value=saved.get('normalize_presets') is True)
        self.system_volume = tk.DoubleVar(value=saved_volume(saved, 'system_volume', 75))
        self.mute = tk.BooleanVar(value=saved.get('mute') is True)
        self.loop = tk.BooleanVar(value=saved.get('loop') is True)
        self.parallel_playback = tk.BooleanVar(value=saved.get('parallel_playback') is True)
        self.filenames_only = tk.BooleanVar(value=saved.get('filenames_only') is True)
        self.input_spec_collapsed = saved.get('input_spec_collapsed') is not False
        self.sources = AudioSources(saved.get('system_audio_sources'))
        self.use_system_audio = tk.BooleanVar(value=self.sources.settings['enabled'])
        self.sources.restore()
        self.use_monitor = tk.BooleanVar(value=saved.get('monitor') is True)
        self.monitor_name = saved.get('monitor_device') if self.use_monitor.get() else None
        if not isinstance(self.monitor_name, str):
            self.monitor_name = None
        self.monitor_checks = [(label, key, tk.BooleanVar(value=saved.get(key, default) is True))
                               for label, key, default in MONITOR_OPTIONS]
        self.routing_help = tk.StringVar()
        self.playback_status = tk.StringVar(value='支持 WAV、MP3、FLAC、OGG 和 AIFF')
        self.device_watch = DeviceWatch()
        self.inputs, self.outputs, default_input, default_output = audio_devices()
        self.preview_device = preview_output_device(self.outputs, default_output)
        self.destination_names = {device.name.casefold(): device.name for device in self.inputs}

        root.title(APP_NAME)
        root.iconbitmap(default=str(APP_ICON))
        root.protocol('WM_DELETE_WINDOW', self._close_window)
        root.withdraw()
        setup_styles(root, self.dark_theme)
        root.bind('<Map>', self._style_window_title_bar, add='+')
        root.bind_class('Toplevel', '<Map>', self._style_window_title_bar, add='+')
        self._build()
        self.preferred = {key: saved.get(key) if isinstance(saved.get(key), str) else ''
                          for key in ('microphone', 'output')}
        self._select_initial_devices(default_input)
        for box, choices, key in (
            (self.rate_box, INPUT_RATES, 'input_rate'),
            (self.channels_box, INPUT_CHANNELS, 'input_channels'),
            (self.depth_box, INPUT_FORMATS, 'input_dtype'),
        ):
            index = next((i for i, value in enumerate(choices.values()) if value == saved.get(key)), 0)
            box.current(index)
        self._update_input_channels()
        self._refresh_presets()
        self._set_preset_layout()
        self._set_gains()
        self._set_running(False)
        self._apply_audio_options()
        root.update_idletasks()
        width = max(860, root.winfo_reqwidth())
        height = max(660, root.winfo_reqheight())
        left = max(0, (root.winfo_screenwidth() - width) // 2)
        top = max(0, (root.winfo_screenheight() - height) // 2)
        root.minsize(720, max(600, height - 60))
        root.geometry(f'{width}x{height}+{left}+{top}')
        # Size the window for the expanded controls before restoring a compact layout.
        self._apply_input_spec_layout()
        root.deiconify()
        self.tray = SystemTray(root.winfo_id(), APP_ICON, RUNNING_ICON)
        for variable in (self.mic_volume, self.clip_volume, self.system_volume, self.mute, self.loop,
                         self.normalize_presets,
                         self.filenames_only, self.use_monitor, *(var for _, _, var in self.monitor_checks)):
            variable.trace_add('write', self._schedule_save)
        for box in (self.rate_box, self.channels_box, self.depth_box):
            box.bind('<<ComboboxSelected>>', self._schedule_save, add='+')
        self._tick()
        if self.settings.read_error:
            messagebox.showwarning('无法重建配置', f'本次启动使用默认设置。\n\n{self.settings.read_error}',
                                   parent=root)
        elif create_settings:
            self._save_settings()
        if self.auto_check_updates.get():
            self.update_check = check_for_update_async(self.update_channel)

    def _build(self):
        page = ttk.Frame(self.root, style='Page.TFrame', padding=(22, 16))
        page.pack(fill='both', expand=True)
        page.columnconfigure(0, weight=1)
        page.rowconfigure(3, weight=1)

        header = ttk.Frame(page, style='Page.TFrame')
        header.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        header.columnconfigure(0, weight=1)
        title_button = ttk.Button(header, text=APP_NAME, command=self._show_about, style='Title.TButton',
                                  cursor='hand2')
        title_button.grid(row=0, column=0, sticky='w')
        title_button.bind('<Return>', lambda _event: title_button.invoke())
        self.connection_status = ttk.Label(header, style='Page.TLabel')
        self.connection_status.grid(row=0, column=1, padx=(8, 14))
        self.toggle_button = ttk.Button(header, text='开启混音', command=self._toggle, style='Accent.TButton')
        self.toggle_button.grid(row=0, column=2, sticky='e')

        self._build_device_settings(page)
        self._build_mix_settings(page)
        self._build_library(page)

        meters = ttk.Frame(page, style='Page.TFrame')
        meters.grid(row=4, column=0, sticky='ew', pady=(10, 0))
        meters.columnconfigure(4, weight=1)
        self.mic_meter = self._meter(meters, '麦克风电平', 0)
        self.out_meter = self._meter(meters, '输出电平', 2)
        self.audio_warning = ttk.Label(meters, style='Warning.TLabel')
        self.audio_warning.grid(row=0, column=4, sticky='e')
        self.theme_button = ttk.Button(meters, text=THEME_LABELS[self.theme_mode], style='Theme.TButton',
                                       width=9, command=self._cycle_theme)
        self.theme_button.grid(row=0, column=5, sticky='e', padx=(8, 0))

    def _close_window(self):
        if not self.tray_active:
            self._request_exit()
        elif self.tray and self.tray.available:
            self.root.withdraw()
        else:
            # Keep a way back to the window if Explorer has lost the icon.
            self.root.iconify()

    def _poll_tray(self):
        action = self.tray.poll(self.tray_active)
        if action == 'exit':
            self._request_exit()
        elif action == 'toggle_active':
            self.tray_active = not self.tray_active
            self._save_settings()
        elif action == 'show':
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        elif action == 'toggle':
            self._toggle()

    def _style_window_title_bar(self, event):
        window = event.widget
        if window is self.root or isinstance(window, tk.Toplevel):
            set_title_bar_mode(window, self.dark_theme)

    def _prefers_dark(self):
        return self.theme_mode == 'dark' or (self.theme_mode == 'system' and system_prefers_dark())

    def _cycle_theme(self):
        modes = tuple(THEME_LABELS)
        self.theme_mode = modes[(modes.index(self.theme_mode) + 1) % len(modes)]
        self.theme_button.configure(text=THEME_LABELS[self.theme_mode])
        self._update_theme()
        self._save_settings()

    def _update_theme(self):
        dark = self._prefers_dark()
        if dark == self.dark_theme:
            return
        self.dark_theme = dark
        setup_styles(self.root, dark)
        set_title_bar_mode(self.root, dark)
        for child in self.root.winfo_children():
            if isinstance(child, tk.Toplevel) and child.winfo_ismapped():
                set_title_bar_mode(child, dark)

    def _show_about(self):
        if self.about_window is not None and self.about_window.winfo_exists():
            self.about_window.lift()
            self.about_window.focus_set()
            return

        about = tk.Toplevel(self.root)
        self.about_window = about
        about.withdraw()
        about.title(f'关于 {APP_NAME}')
        about.transient(self.root)
        about.resizable(False, False)
        about.bind('<Escape>', lambda _event: about.destroy())

        content = ttk.Frame(about, padding=(20, 16))
        content.pack(fill='both', expand=True)
        content.columnconfigure(1, weight=1)
        identity = ttk.Frame(content)
        identity.grid(row=0, column=0, columnspan=2, sticky='ew')
        about.app_icon = tk.PhotoImage(master=about, file=str(ABOUT_ICON))
        ttk.Label(identity, image=about.app_icon).grid(row=0, column=0, rowspan=3, padx=(0, 14))
        ttk.Label(identity, text=f'版本 {APP_VERSION}', style='Section.TLabel').grid(row=0, column=1, sticky='w')
        ttk.Label(identity, text='作者 ZRY233').grid(row=1, column=1, sticky='w', pady=(6, 0))
        ttk.Label(identity, text='关注软件、系统、游戏和电子制作。', style='Muted.TLabel').grid(
            row=2, column=1, sticky='w', pady=(2, 0))
        ttk.Separator(content).grid(row=1, column=0, columnspan=2, sticky='ew', pady=(12, 8))

        links = (
            ('GitHub 仓库', REPOSITORY, REPOSITORY_URL),
            ('个人网站', 'zhangruiyang.top', AUTHOR_WEBSITE),
        )
        for row, (label, text, url) in enumerate(links, start=2):
            ttk.Label(content, text=label).grid(row=row, column=0, sticky='w', padx=(0, 12), pady=3)
            ttk.Button(content, text=text, command=lambda address=url: webbrowser.open(address),
                       cursor='hand2').grid(row=row, column=1, sticky='ew', pady=3)
        ttk.Checkbutton(content, text='启动时自动检查更新', variable=self.auto_check_updates,
                        command=self._change_update_preferences).grid(
            row=4, column=0, columnspan=2, sticky='w', pady=(10, 3))
        ttk.Label(content, text='更新渠道').grid(row=5, column=0, sticky='w', pady=3)
        about.update_channel_box = ttk.Combobox(content, values=tuple(UPDATE_CHANNELS.values()),
                                                state='disabled' if self.manual_update_requested else 'readonly',
                                                width=12)
        about.update_channel_box.set(UPDATE_CHANNELS[self.update_channel])
        about.update_channel_box.grid(row=5, column=1, sticky='ew', pady=3)
        about.update_channel_box.bind('<<ComboboxSelected>>', self._change_update_preferences)

        about.update_status = tk.StringVar(about, value='正在检查更新…' if self.manual_update_requested else '')
        about.update_button = ttk.Button(content, text='检查更新', command=self._check_update_manually,
                                         state='disabled' if self.manual_update_requested else 'normal')
        about.update_button.grid(row=6, column=0, sticky='w', pady=(10, 0))
        ttk.Button(content, text='关闭', command=about.destroy).grid(
            row=6, column=1, sticky='e', pady=(10, 0))
        ttk.Label(content, textvariable=about.update_status, style='Muted.TLabel', wraplength=360).grid(
            row=7, column=0, columnspan=2, sticky='w', pady=(6, 0))

        about.update_idletasks()
        left = self.root.winfo_rootx() + (self.root.winfo_width() - about.winfo_reqwidth()) // 2
        top = self.root.winfo_rooty() + (self.root.winfo_height() - about.winfo_reqheight()) // 2
        about.geometry(f'+{max(0, left)}+{max(0, top)}')
        about.deiconify()
        about.focus_set()

    def _build_device_settings(self, parent):
        routing = ttk.Frame(parent, padding=(16, 12), style='Card.TFrame')
        routing.grid(row=1, column=0, sticky='ew', pady=(0, 10))
        routing.columnconfigure((0, 1), weight=1, uniform='endpoint')
        ttk.Label(routing, text='麦克风输入', style='Section.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(routing, text='混音输出', style='Section.TLabel').grid(row=0, column=1, sticky='w', padx=(10, 0))
        self.mic_box = ttk.Combobox(routing, state='readonly', width=20, postcommand=self._refresh_devices)
        self.output_box = ttk.Combobox(routing, state='readonly', width=20, postcommand=self._refresh_devices)
        self.mic_box.grid(row=1, column=0, sticky='ew', pady=(5, 5), padx=(0, 10))
        self.output_box.grid(row=1, column=1, sticky='ew', pady=(5, 5), padx=(10, 0))
        self.mic_box.bind('<<ComboboxSelected>>', self._update_input_channels)
        self.output_box.bind('<<ComboboxSelected>>', self._update_route)
        for box in (self.mic_box, self.output_box):
            box.bind('<<ComboboxSelected>>', self._device_selected, add='+')
        self.route_label = ttk.Label(routing, textvariable=self.routing_help, style='Muted.TLabel', wraplength=620)
        self.route_label.grid(row=2, column=0, columnspan=2, sticky='w')
        self.cable_button = ttk.Button(routing, text='获取虚拟声卡', command=lambda: webbrowser.open(CABLE_URL))
        self.cable_button.grid(row=2, column=1, sticky='e')
        self._build_input_spec(routing)

    def _build_mix_settings(self, parent):
        gains = ttk.Frame(parent, padding=(16, 10), style='Card.TFrame')
        gains.grid(row=2, column=0, sticky='ew', pady=(0, 10))
        gains.columnconfigure((0, 1, 2), weight=1, uniform='gain')
        self.mic_amount = self._gain_control(gains, 0, '麦克风音量', self.mic_volume, (0, 10), ('静音', self.mute))
        self.clip_amount = self._gain_control(gains, 1, '预设音量', self.clip_volume, 5,
                                              ('音量均衡', self.normalize_presets))
        self.system_amount = self._gain_control(gains, 2, '系统音量', self.system_volume, (10, 0))
        self._build_audio_options(gains)

        # Keep equal sliders when possible. Reserve space for the percentage
        # and move the checkboxes below the sliders only at very narrow widths.
        groups = [v.master for v in (self.mic_amount, self.clip_amount, self.system_amount)]
        widths = [sum(c.winfo_reqwidth() for c in group.grid_slaves(row=0)) + 18 for group in groups]
        checks = [group.grid_slaves(row=0, column=1)[0] for group in groups[:2]]
        compact = None

        def reflow(event):
            nonlocal compact
            narrow = event.width < sum(widths) + 36
            if narrow == compact:
                return
            compact = narrow
            for index, check in enumerate(checks):
                gains.columnconfigure(index, minsize=0 if narrow else widths[index])
                check.grid_configure(row=2 if narrow else 0, column=0 if narrow else 1,
                                     columnspan=3 if narrow else 1)

        gains.bind('<Configure>', reflow)

    def _open_audio_library(self):
        if self.audio_library is None:
            self.audio_library = AudioLibraryWindow(self)
        if self.audio_library.hidden:
            self.audio_library.hidden = False
            self.audio_library.deiconify()
        self.audio_library.lift()
        self.audio_library.table.focus_set()

    def _build_library(self, parent):
        library = ttk.Frame(parent, padding=(16, 11), style='Card.TFrame')
        library.grid(row=3, column=0, sticky='nsew')
        library.columnconfigure(0, weight=1)
        library.rowconfigure(1, weight=1)
        toolbar = ttk.Frame(library)
        toolbar.grid(row=0, column=0, sticky='ew', pady=(0, 7))
        toolbar.columnconfigure(0, weight=1)
        heading = ttk.Frame(toolbar)
        heading.grid(row=0, column=0, sticky='w', padx=(0, 8))
        ttk.Label(heading, text='音频预设', style='Section.TLabel').pack(side='left', padx=(0, 18))
        ttk.Button(heading, text='下点音频', width=0, cursor='hand2',
                   command=self._open_audio_library).pack(side='left')
        actions = ttk.Frame(toolbar)
        actions.grid(row=0, column=1, sticky='e')
        ttk.Checkbutton(actions, text='仅显示文件名', variable=self.filenames_only,
                        command=self._set_preset_layout).pack(side='left', padx=(0, 10))
        ttk.Button(actions, text='打开目录', command=self._open_audio_directory,
                   width=0).pack(side='left', padx=(0, 6))
        ttk.Button(actions, text='添加音频', command=self._add_presets,
                   width=0).pack(side='left', padx=(0, 6))
        self.remove_button = ttk.Button(actions, text='移除', command=self._remove_preset, width=0)
        self.remove_button.pack(side='left')

        def reflow_toolbar(event):
            if not toolbar.winfo_ismapped():
                return
            wrap = event.width < heading.winfo_reqwidth() + actions.winfo_reqwidth() + 8
            if actions.grid_info()['row'] != int(wrap):
                actions.grid_configure(row=int(wrap), column=0 if wrap else 1, sticky='w' if wrap else 'e',
                                       pady=(4, 0) if wrap else 0)

        toolbar.bind('<Configure>', reflow_toolbar)

        table = ttk.Frame(library)
        table.grid(row=1, column=0, sticky='nsew')
        table.columnconfigure(0, weight=1)
        table.rowconfigure(1, weight=1)
        self.preset_list = PresetGrid(table, on_selection=self._update_play_buttons,
                                      on_play=self._activate_preset, on_stop=self._stop_preset_row)
        self.preset_list.grid(row=1, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(table, orient='vertical')
        scrollbar.grid(row=1, column=1, sticky='ns')
        self.preset_list.set_scrollbar(scrollbar)

        controls = ttk.Frame(library)
        controls.grid(row=2, column=0, sticky='ew', pady=(8, 0))
        playback = ttk.Frame(controls)
        playback.columnconfigure((0, 1), weight=1, uniform='playback')
        self.preview_button = ttk.Button(playback, text='试听', command=self._toggle_preview)
        self.preview_button.grid(row=0, column=0, sticky='ew', padx=(0, 6))
        self.play_button = ttk.Button(playback, text='播放选中', command=self._toggle_playback)
        self.play_button.grid(row=0, column=1, sticky='ew', padx=(0, 6))
        ttk.Checkbutton(playback, text='循环', variable=self.loop, command=self._set_loop).grid(
            row=0, column=2, padx=4)
        ttk.Checkbutton(playback, text='并行播放', variable=self.parallel_playback, command=self._set_parallel).grid(
            row=0, column=3, padx=4)
        ttk.Button(controls, text='快捷键', command=self._open_hotkey_window).pack(side='right', padx=(6, 0))
        playback.pack(side='left')
        ttk.Label(library, textvariable=self.playback_status, style='Muted.TLabel', wraplength=630).grid(
            row=3, column=0, sticky='w', pady=(7, 0))

    def _build_input_spec(self, parent):
        ttk.Separator(parent).grid(row=3, column=0, columnspan=2, sticky='ew', pady=(10, 8))
        header = ttk.Frame(parent)
        header.grid(row=4, column=0, columnspan=2, sticky='ew')
        ttk.Label(header, text='麦克风规格', style='Section.TLabel').pack(side='left')
        self.spec_toggle = ttk.Button(header, text='▴ 收起', width=0, style='Theme.TButton',
                                      cursor='hand2', command=self._toggle_input_spec)
        self.spec_toggle.pack(side='left', padx=(8, 12))
        self.actual_spec = ttk.Label(header, style='Muted.TLabel')
        self.actual_spec.pack(side='right')

        self.spec_fields = spec = ttk.Frame(parent)
        spec.grid(row=5, column=0, columnspan=2, sticky='ew')
        spec.columnconfigure((0, 1, 2), weight=1, uniform='spec')
        boxes = []
        for column, (label, choices) in enumerate((('采样率', INPUT_RATES), ('声道', INPUT_CHANNELS), ('位深', INPUT_FORMATS))):
            padx = (0, 8) if column < 2 else 0
            ttk.Label(spec, text=label, style='Muted.TLabel').grid(row=0, column=column, sticky='w', pady=(4, 1))
            box = ttk.Combobox(spec, values=tuple(choices), state='readonly', width=12)
            box.grid(row=1, column=column, sticky='ew', padx=padx)
            boxes.append(box)
        self.rate_box, self.channels_box, self.depth_box = boxes

    def _toggle_input_spec(self):
        self.input_spec_collapsed = not self.input_spec_collapsed
        self._apply_input_spec_layout()
        self._save_settings()

    def _apply_input_spec_layout(self):
        if self.input_spec_collapsed:
            self.spec_fields.grid_remove()
            self.spec_toggle.configure(text='▾ 展开')
        else:
            self.spec_fields.grid()
            self.spec_toggle.configure(text='▴ 收起')
        self._update_input_spec_summary()

    def _update_input_spec_summary(self):
        stream = self.mixer.stream
        if stream is not None:
            channels = '单声道' if stream.channels[0] == 1 else '立体声'
            depth = '16 位整数' if stream.dtype[0] == 'int16' else '32 位浮点'
            text = f'当前  {stream.samplerate:g} Hz · {channels} · {depth}'
        elif self.input_spec_collapsed:
            rate = self.rate_box.get()
            channels = self.channels_box.get()
            if rate == '自动':
                rate = '采样率自动'
            if channels == '自动':
                channels = '声道自动'
            text = f'{rate} · {channels} · {self.depth_box.get()}'
        else:
            text = ''
        self.actual_spec.configure(text=text)

    def _build_audio_options(self, parent):
        ttk.Separator(parent).grid(row=1, column=0, columnspan=3, sticky='ew', pady=(6, 5))
        controls = ttk.Frame(parent)
        controls.grid(row=2, column=0, columnspan=3, sticky='ew')
        controls.columnconfigure(0, weight=1)

        monitor = ttk.Frame(controls)
        monitor.grid(row=0, column=0, sticky='w')
        ttk.Checkbutton(monitor, text='本机监听', variable=self.use_monitor,
                        command=self._monitor_changed).pack(side='left', padx=(0, 10))
        sources = ttk.Frame(monitor, padding=(6, 2), style='MonitorSources.TFrame')
        sources.pack(side='left')
        for label, _key, variable in self.monitor_checks:
            ttk.Checkbutton(sources, text=label, variable=variable, style='MonitorSources.TCheckbutton',
                            command=self._apply_audio_options).pack(side='left', padx=(0, 4))

        capture = ttk.Frame(controls)
        capture.grid(row=0, column=1, padx=(12, 0), sticky='e')
        ttk.Checkbutton(capture, text='接入系统音频', variable=self.use_system_audio,
                        command=self._change_system_audio_enabled).pack(side='left')
        self.audio_source_button = ttk.Button(capture, width=15, style='AudioSource.TButton',
                                              command=self._open_audio_picker)
        self.audio_source_button.pack(side='left', padx=(8, 0))
        self.audio_source_button.bind('<Enter>', self._schedule_audio_source_hint)
        self.audio_source_button.bind('<Leave>', self._hide_audio_source_hint)
        self.audio_source_button.bind('<ButtonPress-1>', self._hide_audio_source_hint, add='+')
        self.audio_source_font = font.Font(root=self.root, font=ttk.Style(self.root).lookup('AudioSource.TButton', 'font'))
        self._update_audio_source_button()

        def reflow(_event):
            # Keep one row while the hidden window measures its initial size.
            if not controls.winfo_ismapped():
                return
            width = controls.winfo_width()
            wrap = capture.winfo_reqwidth() + monitor.winfo_reqwidth() + 12 > width
            row = capture.grid_info()['row']
            if wrap and row == 0:
                capture.grid_configure(row=1, column=0, columnspan=2, padx=0, pady=(4, 0), sticky='w')
            elif not wrap and row == 1:
                capture.grid_configure(row=0, column=1, columnspan=1, padx=(12, 0), pady=0, sticky='e')

        controls.bind('<Configure>', reflow)
        capture.bind('<Configure>', reflow)

    def _open_audio_picker(self):
        self._hide_audio_source_hint()
        try:
            apps = running_audio_apps()
        except OSError as error:
            messagebox.showerror('无法读取正在运行的软件', str(error), parent=self.root)
            return
        listed = {app.pid for app in apps}
        apps.extend(target.app for pid, target in self.sources.targets.items() if pid not in listed and target.alive)
        matched, unavailable = self.sources.match(apps)
        selected = self.sources.targets.keys() | matched.keys()
        ProcessPicker(self.audio_source_button, apps, selected, self.sources.capture_all,
                      self._select_audio_apps, unavailable=unavailable)

    def _update_audio_source_button(self):
        if self.audio_source_hint is not None:
            self._hide_audio_source_hint()
            self._show_audio_source_hint()
        if self.sources.capture_all:
            label = ALL_SYSTEM_AUDIO
        elif len(self.sources.targets) == 1:
            label = next(iter(self.sources.targets.values())).app.executable
        elif self.sources.targets:
            label = f'{len(self.sources.targets)} 个进程'
        elif self.sources.settings['mode'] == 'processes' and self.sources.settings['programs']:
            label = '等待进程'
        else:
            label = '请选择进程'

        suffix = f' {self.system_status or "▾"}'
        measure = self.audio_source_font.measure
        suffix_width = max(measure(f' {symbol}') for symbol in ('▾', '✓', *SYSTEM_AUDIO_SPINNER))
        text_width = measure('0') * int(self.audio_source_button['width']) - suffix_width
        if measure(label) > text_width:
            while label and measure(label + '…') > text_width:
                label = label[:-1]
            label += '…'
        self.audio_source_button.configure(text=label + suffix)

    def _schedule_audio_source_hint(self, _event=None):
        self._hide_audio_source_hint()
        self.audio_source_hint_job = self.root.after(350, self._show_audio_source_hint)

    def _show_audio_source_hint(self):
        self.audio_source_hint_job = None
        system = self.mixer.system_inputs
        button = self.audio_source_button
        if not system or None in system or not button.winfo_ismapped() or self.root.grab_current() is not None:
            return
        if not all(source.capture.ready.is_set() for source in system.values()):
            return
        lines = []
        for pid in system:
            target = self.sources.targets.get(pid)
            lines.append((pid, f'{target.app.executable} ({pid})' if target is not None else f'PID {pid}'))

        top = button.winfo_rooty()
        below = top + button.winfo_height() + 5
        screen_height = button.winfo_screenheight()
        space = max(top, screen_height - below) - 24
        rows = max(2, space // self.audio_source_font.metrics('linespace'))
        if len(lines) > rows:
            lines = lines[:rows - 1] + [(None, f'另有 {len(lines) - rows + 1} 个，点击查看')]

        hint = tk.Toplevel(self.root)
        hint.withdraw()
        hint.transient(self.root)
        hint.overrideredirect(True)
        panel = ttk.Frame(hint, style='Card.TFrame', padding=(9, 6))
        panel.pack(fill='both', expand=True)
        markers = {}
        wraplength = min(600, button.winfo_screenwidth() - 60)
        for row, (pid, text) in enumerate(lines):
            ttk.Label(panel, text=text, wraplength=wraplength).grid(row=row, column=0, sticky='w')
            if pid is not None:
                marker = ttk.Label(panel, width=2, anchor='center', style='AudioActivity.TLabel')
                marker.grid(row=row, column=1, sticky='e')
                markers[pid] = marker
        hint.update_idletasks()
        width, height = hint.winfo_reqwidth(), hint.winfo_reqheight()
        x = max(4, min(button.winfo_rootx(), button.winfo_screenwidth() - width - 4))
        y = below if below + height <= screen_height - 4 else max(4, top - height - 5)
        hint.geometry(f'+{x}+{y}')
        hint.deiconify()
        hint.lift()
        self.audio_source_hint = hint
        VisibleProcessActivity(hint, markers)

    def _hide_audio_source_hint(self, _event=None):
        if self.audio_source_hint_job is not None:
            self.root.after_cancel(self.audio_source_hint_job)
            self.audio_source_hint_job = None
        if self.audio_source_hint is not None:
            self.audio_source_hint.destroy()
            self.audio_source_hint = None

    def _select_audio_apps(self, capture_all, apps, unavailable=()):
        failures = self.sources.select(capture_all, apps, unavailable)
        self._sync_system_audio()
        self._update_audio_source_button()
        self._save_settings()
        if failures:
            messagebox.showerror('部分进程无法选择', '\n'.join(failures), parent=self.root)

    def _change_system_audio_enabled(self):
        self.sources.settings['enabled'] = self.use_system_audio.get()
        self._apply_audio_options()
        self._save_settings()

    def _update_input_channels(self, _event=None):
        index = self.mic_box.current()
        choices = tuple(INPUT_CHANNELS) if index < 0 or self.inputs[index].channels >= 2 else ('自动', '单声道')
        self.channels_box.configure(values=choices)
        if self.channels_box.current() < 0:
            self.channels_box.current(0)
        self._update_input_spec_summary()

    def _gain_control(self, parent, column, title, variable, padx, option=None):
        group = ttk.Frame(parent)
        group.grid(row=0, column=column, sticky='ew', padx=padx)
        group.columnconfigure(0, weight=1)
        ttk.Label(group, text=title).grid(row=0, column=0, sticky='w')
        if option:
            label, checked = option
            ttk.Checkbutton(group, text=label, variable=checked, command=self._set_gains).grid(
                row=0, column=1, padx=(0, 5))
        value = ttk.Label(group, text='100%', style='Muted.TLabel')
        group.columnconfigure(2, minsize=value.winfo_reqwidth())
        value.grid(row=0, column=2, sticky='e')

        def change_volume(raw):
            variable.set(round(float(raw)))
            self._set_gains()

        remainder = 0

        def wheel(event):
            nonlocal remainder
            remainder += event.delta
            steps = int(remainder / 120)
            remainder -= steps * 120
            if steps:
                scale.set(round(variable.get()) + steps)
            return 'break'

        scale = ttk.Scale(group, from_=0, to=100, variable=variable, command=change_volume)
        scale.grid(row=1, column=0, columnspan=3, sticky='ew', pady=(4, 2))
        scale.bind('<MouseWheel>', wheel)
        return value

    @staticmethod
    def _meter(parent, title, column):
        ttk.Label(parent, text=title, style='Page.TLabel').grid(row=0, column=column, padx=(0, 8))
        widget = ttk.Progressbar(parent, length=99, maximum=60)
        widget.grid(row=0, column=column + 1, padx=(0, 20))
        return widget

    def _target_name(self, device):
        name = device.name.casefold()
        if 'lzvirtualdevice' in name and '虚拟扬声器' in name:
            target = name.replace('虚拟扬声器', '虚拟麦克风')
            return self.destination_names.get(target)
        if name.startswith('cable') and ' input' in name:
            target = name.replace(' input', ' output', 1)
            return self.destination_names.get(target)
        return None

    def _refresh_devices(self):
        # Device indices are valid for one PortAudio initialization only.
        mixer = self.mixer
        rate = int(mixer.stream.samplerate) if mixer.stream is not None else None
        clips = mixer.clips
        previous = self.preview_device
        previews = mixer.preview_clips
        try:
            mixer.stop_preview()
            if rate is not None:
                mixer.stop()
            reset_audio_devices()
            self.inputs, self.outputs, default_input, default_output = audio_devices()
        except (sd.PortAudioError, OSError) as error:
            self.inputs, self.outputs, default_input, default_output = [], [], -1, -1
            self.playback_status.set(f'设备刷新失败，请稍后重试 · {error}')
        self.preview_device = preview_output_device(self.outputs, default_output)
        # Keep the cursors only when the same local output can play them at the same rate.
        output = self.preview_device
        if not previous or not output or (previous.name, previous.sample_rate) != (output.name, output.sample_rate):
            self.playback.stop(set(self.playback.preview_pending), mixed=False)
        elif previews:
            try:
                mixer.resume_preview(previews, output)
            except sd.PortAudioError as error:
                self.playback_status.set(f'试听恢复失败 · {error}')
        self.destination_names = {device.name.casefold(): device.name for device in self.inputs}
        self._select_initial_devices(default_input)
        self._update_input_channels()
        if rate is None:
            self._update_play_buttons()
            return

        mic, out = self.mic_box.current(), self.output_box.current()
        if min(mic, out) >= 0:
            try:
                self._start_stream(self.inputs[mic], self.outputs[out], rate)
            except sd.PortAudioError as error:
                self.playback_status.set(f'混音恢复失败 · {error}')
            else:
                mixer.clips = clips
                self._apply_audio_options()
                self._update_play_buttons()
                return
        else:
            self.playback_status.set('混音设备已断开，重新连接后可开启混音')
        self.playback.stop_mix()
        self._set_running(False)

    def _device_selected(self, event):
        key = 'microphone' if event.widget is self.mic_box else 'output'
        self.preferred[key] = event.widget.get()
        self._schedule_save()

    def _select_initial_devices(self, default_input):
        virtual_outputs = [device for device in self.outputs if self._target_name(device)]
        virtual_inputs = {self._target_name(device) for device in virtual_outputs}
        mic_choices = [device for device in self.inputs if device.name not in virtual_inputs]
        microphone = next((device for device in mic_choices if device.index == default_input), None)
        default_mic = microphone or next(iter(mic_choices), None) or next(iter(self.inputs), None)
        default_output = next(iter(virtual_outputs), None)
        for box, devices, key, default in (
            (self.mic_box, self.inputs, 'microphone', default_mic),
            (self.output_box, self.outputs, 'output', default_output),
        ):
            box.configure(values=[device.name for device in devices])
            wanted = self.preferred[key]
            if not wanted and default is not None:
                wanted = self.preferred[key] = default.name
            if wanted and any(device.name == wanted for device in devices):
                box.set(wanted)
            else:
                box.set(f'{wanted}（未连接）' if wanted else '')
        self._update_route()

    def _update_route(self, _event=None):
        output_index = self.output_box.current()
        destination = self._target_name(self.outputs[output_index]) if output_index >= 0 else None
        if not self.inputs:
            help_text = '未找到麦克风，连接后将自动刷新。'
        elif output_index < 0:
            help_text = '请选择虚拟声卡的播放端，连接后将自动刷新。'
        elif destination:
            help_text = f'接收软件的麦克风选 {destination}'
        else:
            help_text = '若要让其他软件接收混音，请选择虚拟声卡的播放端。'
        self.routing_help.set(help_text)
        if destination:
            self.route_label.configure(wraplength=620)
            self.route_label.grid_configure(padx=0)
            self.cable_button.grid_remove()
        else:
            self.route_label.configure(wraplength=500)
            self.route_label.grid_configure(padx=(0, 140))
            self.cable_button.grid()

    def _set_gains(self, _value=None):
        self.mixer.mic_gain = 0.0 if self.mute.get() else self.mic_volume.get() / 100
        self.mixer.clip_gain = self.clip_volume.get() / 100
        self.mixer.normalize_presets = self.normalize_presets.get()
        self.mixer.system_gain = self.system_volume.get() / 100
        self.mic_amount.configure(text='已静音' if self.mute.get() else f'{self.mic_volume.get():.0f}%')
        self.clip_amount.configure(text=f'{self.clip_volume.get():.0f}%')
        self.system_amount.configure(text=f'{self.system_volume.get():.0f}%')

    def _monitor_changed(self):
        self.monitor_name = None
        self._apply_audio_options()

    def _apply_audio_options(self, _event=None):
        self.mixer.monitor_sources = tuple(variable.get() for _, _, variable in self.monitor_checks)
        self.monitor_retry = 0
        self.monitor_warning = ''
        if self.mixer.stream is None:
            return
        self._sync_system_audio()
        self._sync_monitor()

    def _sync_monitor(self):
        mixer = self.mixer
        self.monitor_retry = 0
        self.monitor_warning = ''
        if not self.use_monitor.get() or not any(mixer.monitor_sources):
            mixer.stop_monitor()
            return
        if mixer.monitor_stream is not None:
            return
        device = self.preview_device
        if self.monitor_name:
            device = next((d for d in self.outputs if d.name == self.monitor_name), None)
        if device is None:
            self.monitor_warning = '等待监听设备重连'
            return
        if mixer.stream.device[1] == device.index:
            if not all(mixer.monitor_sources):
                self.monitor_warning = '混音与监听输出相同'
            return
        self.monitor_name = device.name
        try:
            mixer.start_monitor(device)
        except sd.PortAudioError:
            self.monitor_warning = '监听暂不可用，正在重试'
            self.monitor_retry = monotonic() + 3

    def _sync_system_audio(self):
        if self.mixer.stream is None:
            return
        self.mixer.set_system_audio(self.sources.process_ids() if self.use_system_audio.get() else ())

    def _poll_audio_options(self):
        self.mixer.reap_captures()
        errors = {pid: source.capture.error for pid, source in self.mixer.system_inputs.items() if source.capture.error}
        removed = {pid: target for pid, target in self.sources.targets.items() if pid in errors or not target.alive}
        if removed or errors:
            for pid in removed:
                self.sources.targets.pop(pid)
            if None in errors:
                self.use_system_audio.set(False)
            self._sync_system_audio()
            self._update_audio_source_button()
            for target in removed.values():
                target.close()
            if errors:
                descriptions = []
                for pid, error in errors.items():
                    label = removed[pid].app.executable if pid in removed else ALL_SYSTEM_AUDIO
                    descriptions.append(f'{label} · {error}')
                messagebox.showerror('系统音频接入失败', '\n'.join(descriptions), parent=self.root)

        system = self.mixer.system_inputs
        status = ''
        if system:
            if all(source.capture.ready.is_set() for source in system.values()):
                status = '✓'
            else:
                status = SYSTEM_AUDIO_SPINNER[int(monotonic() * 8) % len(SYSTEM_AUDIO_SPINNER)]
        if status != self.system_status:
            self.system_status = status
            self._update_audio_source_button()

        monitor = self.mixer.monitor_stream
        if monitor is not None:
            try:
                active = monitor.active
            except sd.PortAudioError:
                active = False
            if not active:
                self.mixer.stop_monitor()
                self.monitor_warning = '等待监听设备重连'
                self.monitor_retry = monotonic() + 2
        elif self.monitor_retry and self.mixer.stream is not None and monotonic() >= self.monitor_retry:
            self._sync_monitor()

    def _set_loop(self):
        loop = self.loop.get()
        for clip in self.mixer.clips.values():
            clip.loop = loop
        for path, clip in self.mixer.preview_clips.items():
            if path in self.playback.hotkey_previews:
                clip.loop = loop

    def _set_parallel(self):
        if not self.parallel_playback.get():
            self.playback.keep_latest()
            self._update_play_buttons()
        self._save_settings()

    def _schedule_save(self, *_args):
        if self.closed:
            return
        if self.save_id is not None:
            self.root.after_cancel(self.save_id)
        self.save_id = self.root.after(400, self._save_settings)

    def _save_settings(self):
        if self.save_id is not None:
            self.root.after_cancel(self.save_id)
            self.save_id = None
        if self.settings.read_error:
            return False
        data = {
            **self.preferred,
            'input_rate': INPUT_RATES[self.rate_box.get()],
            'input_channels': INPUT_CHANNELS[self.channels_box.get()],
            'input_dtype': INPUT_FORMATS[self.depth_box.get()],
            'input_spec_collapsed': self.input_spec_collapsed,
            'mic_volume': self.mic_volume.get(), 'clip_volume': self.clip_volume.get(),
            'normalize_presets': self.normalize_presets.get(),
            'system_volume': self.system_volume.get(),
            'system_audio_sources': self.sources.settings,
            'monitor': self.use_monitor.get(), 'monitor_device': self.monitor_name,
            'filenames_only': self.filenames_only.get(),
            'theme': self.theme_mode,
            'parallel_playback': self.parallel_playback.get(),
            'auto_check_updates': self.auto_check_updates.get(),
            'tray_active': self.tray_active,
            'update_channel': self.update_channel,
            'mute': self.mute.get(), 'loop': self.loop.get(), 'presets': [str(path) for path in self.manual_presets],
            'preset_hotkeys': {
                (path.relative_to(self.settings_path.parent).as_posix()
                 if path.is_relative_to(self.settings_path.parent) else str(path)): hotkey.label
                for path, hotkey in self.preset_hotkeys.items()
            },
        }
        data.update({key: variable.get() for _label, key, variable in self.monitor_checks})
        try:
            self.settings.save(data)
        except OSError as error:
            messagebox.showwarning('设置保存失败', str(error), parent=self.root)
            return False
        return True

    def _is_folder_audio(self, path):
        return path.parent == self.audio_directory and path.suffix.lower() in AUDIO_SUFFIXES

    def _read_audio_directory(self):
        try:
            with os.scandir(self.audio_directory) as entries:
                files = [self.audio_directory / entry.name for entry in entries
                         if entry.name.lower().endswith(AUDIO_SUFFIXES) and entry.is_file()]
        except FileNotFoundError:
            return []
        except OSError:
            return self.folder_presets
        return sorted(files, key=lambda path: path.name.casefold())

    def _open_audio_directory(self):
        try:
            self.audio_directory.mkdir(exist_ok=True)
            os.startfile(self.audio_directory)
        except OSError as error:
            messagebox.showerror('无法打开音频目录', str(error), parent=self.root)

    def _selected_preset(self):
        index = self.preset_list.index
        return self.presets[index] if index is not None else None

    def _set_preset_layout(self):
        self.preset_list.set_compact(self.filenames_only.get())
        self._update_play_buttons()

    def _refresh_presets(self, selected=None):
        previous = self._selected_preset()
        previous_index = self.preset_indices.get(previous, 0)
        selected = selected or previous
        previous_paths = self.preset_indices.keys()
        self.presets = self.folder_presets + self.manual_presets
        self.preset_indices = {path: index for index, path in enumerate(self.presets)}
        removed = previous_paths - self.preset_indices.keys()
        if removed:
            self.playback.stop(removed)
            if self.audio_library is not None:
                self.audio_library.presets_removed(removed)
        index = None
        if self.presets:
            index = self.preset_indices.get(selected, min(previous_index, len(self.presets) - 1))
        self.preset_list.set_entries(((path.name, str(path.parent)) for path in self.presets), index)
        self._update_play_buttons()
        self._sync_preset_hotkeys()

    def _register_preset_hotkey(self, hotkey):
        if self.global_hotkeys is None:
            self.global_hotkeys = GlobalHotkeys(self.root.winfo_id())
        self.global_hotkeys.register(hotkey)

    def _sync_preset_hotkeys(self):
        desired = {}
        for path in self.presets:
            hotkey = self.preset_hotkeys.get(path)
            if hotkey is not None:
                desired.setdefault(hotkey, path)
        if self.global_hotkeys is not None:
            for hotkey in self.active_preset_hotkeys.keys() - desired.keys():
                self.global_hotkeys.unregister(hotkey)
        self.active_preset_hotkeys = {}
        for hotkey, path in desired.items():
            try:
                self._register_preset_hotkey(hotkey)
            except OSError:
                continue
            self.active_preset_hotkeys[hotkey] = path
        self._schedule_hotkeys()
        if self.hotkey_window is not None:
            self.hotkey_window.refresh(self.presets, self.preset_hotkeys, self.active_preset_hotkeys)

    def _open_hotkey_window(self):
        if self.hotkey_window is None:
            self.hotkey_window = HotkeyWindow(self.root, self._set_preset_hotkey, self._close_hotkey_window)
            self.hotkey_window.refresh(self.presets, self.preset_hotkeys, self.active_preset_hotkeys,
                                       self._selected_preset())
            self.hotkey_window.show_centered()
        self.hotkey_window.lift()
        if not self.hotkey_window.recording:
            self.hotkey_window.table.focus_set()

    def _close_hotkey_window(self):
        self.hotkey_window = None

    def _set_preset_hotkey(self, path, hotkey):
        if hotkey is None:
            self.preset_hotkeys.pop(path, None)
        else:
            if path not in self.presets:
                return '此音频当前不在预设列表中。'
            if any(other != path and assigned == hotkey for other, assigned in self.preset_hotkeys.items()):
                return '这个快捷键已绑定到另一段预设音频。'
            try:
                self._register_preset_hotkey(hotkey)
            except OSError:
                return '无法注册这个快捷键，请试试其他组合。'
            self.preset_hotkeys[path] = hotkey
        self._sync_preset_hotkeys()
        if not self._save_settings():
            return '快捷键已应用到本次运行，配置文件保存失败。'

    def _add_presets(self):
        files = filedialog.askopenfilenames(parent=self.root, title='添加预设音频', initialdir=self.audio_directory, filetypes=[
            ('音频文件', ' '.join(f'*{suffix}' for suffix in AUDIO_SUFFIXES)), ('所有文件', '*'),
        ])
        if not files:
            return
        paths = [Path(file) for file in files]
        external_paths = (path for path in paths if not self._is_folder_audio(path))
        self.manual_presets = list(dict.fromkeys([*self.manual_presets, *external_paths]))
        self.folder_presets = self._read_audio_directory()
        self._refresh_presets(paths[0])
        self._save_settings()

    def _ask_remove_preset(self, path, external):
        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        dialog.title('移除音频预设')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.bind('<Escape>', lambda _event: dialog.destroy())
        choice = None

        def choose(action):
            nonlocal choice
            choice = action
            dialog.destroy()

        panel = ttk.Frame(dialog, padding=(20, 16))
        panel.pack(fill='both', expand=True)
        title = '如何移除导入的音频？' if external else '移除此预设会删除 audio 目录中的文件'
        ttk.Label(panel, text=title, style='Section.TLabel').pack(anchor='w')
        ttk.Label(panel, text=str(path), wraplength=520, style='Muted.TLabel').pack(anchor='w', pady=(8, 12))
        if external:
            detail = ('「仅移除记录」会保留原文件。\n'
                      '「同时删除文件」会移除记录，并把原文件移到回收站。')
        else:
            detail = '文件会移到 Windows 回收站，你可以从回收站还原。'
        ttk.Label(panel, text=detail, wraplength=520).pack(anchor='w')
        buttons = ttk.Frame(panel)
        buttons.pack(anchor='e', pady=(16, 0))
        if external:
            ttk.Button(buttons, text='仅移除记录', width=0, command=lambda: choose('record')).pack(side='left')
        ttk.Button(buttons, text='同时删除文件' if external else '删除文件', width=0, style='Danger.TButton',
                   command=lambda: choose('recycle')).pack(side='left', padx=(8, 0))
        cancel = ttk.Button(buttons, text='取消', width=0, command=dialog.destroy)
        cancel.pack(side='left', padx=(8, 0))

        dialog.update_idletasks()
        left = self.root.winfo_rootx() + (self.root.winfo_width() - dialog.winfo_reqwidth()) // 2
        top = self.root.winfo_rooty() + (self.root.winfo_height() - dialog.winfo_reqheight()) // 2
        dialog.geometry(f'+{max(0, left)}+{max(0, top)}')
        dialog.deiconify()
        dialog.grab_set()
        cancel.focus_set()
        self.root.wait_window(dialog)
        return choice

    def _remove_preset(self):
        path = self._selected_preset()
        external = path in self.manual_presets
        if not external and (path not in self.folder_presets or not self._is_folder_audio(path)):
            return
        action = self._ask_remove_preset(path, external)
        if action is None:
            return
        if action == 'recycle':
            cursors = (self.mixer.clips.get(path), self.mixer.preview_clips.get(path))
            self._stop_preset(path)
            self.mixer.stream_pump.release(cursors)
            try:
                recycle_file(path)
            except OSError as error:
                messagebox.showerror('无法移到回收站', str(error), parent=self.root)
                return
        if external:
            self.manual_presets.remove(path)
        else:
            self.folder_presets = self._read_audio_directory()
        self.preset_hotkeys.pop(path, None)
        self._refresh_presets()
        self._save_settings()

    def _set_running(self, running):
        self.root.iconbitmap(str(RUNNING_ICON if running else APP_ICON))
        if self.tray:
            self.tray.set_running(running)
        self.connection_status.configure(text='●  正在混音' if running else '○  混音已停止',
                                         style='Live.TLabel' if running else 'Page.TLabel')
        self.toggle_button.configure(text='关闭混音' if running else '开启混音',
                                     style='TButton' if running else 'Accent.TButton')
        for box in (self.mic_box, self.output_box, self.rate_box, self.channels_box, self.depth_box):
            box.configure(state='disabled' if running else 'readonly')
        self._update_input_spec_summary()
        self._update_play_buttons()

    def _toggle(self):
        if self.mixer.stream is not None:
            self._stop_mixer()
            return
        mic_index, out_index = self.mic_box.current(), self.output_box.current()
        if min(mic_index, out_index) < 0:
            messagebox.showinfo('请选择设备', '选择一个麦克风输入和一个混音输出，再开启混音。', parent=self.root)
            return
        microphone, output = self.inputs[mic_index], self.outputs[out_index]
        if microphone.name == self._target_name(output):
            messagebox.showinfo('请选择实体麦克风', '虚拟声卡的录音端请在接收软件中选择，以避免回授。', parent=self.root)
            return
        try:
            self._start_stream(microphone, output, INPUT_RATES[self.rate_box.get()])
        except sd.PortAudioError as error:
            messagebox.showerror('无法开启混音',
                                 f'请检查音频设备和麦克风权限，或恢复自动采样率、自动声道后重试。\n\n{error}',
                                 parent=self.root)
            return
        self._set_running(True)
        self._apply_audio_options()

    def _start_stream(self, microphone, output, rate):
        self.mixer.start(microphone, output, sample_rate=rate,
                         input_channels=INPUT_CHANNELS[self.channels_box.get()],
                         input_dtype=INPUT_FORMATS[self.depth_box.get()])

    def _stop_mixer(self):
        self._stop_playback()
        try:
            self.mixer.stop()
        except sd.PortAudioError as error:
            self.playback_status.set(f'关闭设备时出错 · {error}')
        self._set_running(False)

    def _stop_preset_row(self, index):
        self._stop_preset(self.presets[index])

    def _activate_preset(self, path=None):
        if self.mixer.stream is None:
            self._preview_selected(path)
        else:
            self._play_selected(path)

    def _play_selected(self, path=None):
        path = path or self._selected_preset()
        if self.mixer.stream is None or path is None:
            return
        self.playback_status.set(f'正在读取 · {path.name}')
        self.playback.request(path, int(self.mixer.stream.samplerate), parallel=self.parallel_playback.get())
        self._schedule_playback()
        self._update_play_buttons()

    def _stop_playback(self):
        self.playback.stop_mix()
        self.playback_status.set('已停止播放' if self.presets else '支持 WAV、MP3、FLAC、OGG 和 AIFF')
        self._update_play_buttons()

    @staticmethod
    def _is_playing(path, pending, clips):
        clip = clips.get(path)
        return path in pending or (clip is not None and not clip.finished)

    def _toggle_playback(self):
        path = self._selected_preset()
        if self._is_playing(path, self.playback.pending, self.mixer.clips):
            self._stop_preset(path, preview=False)
        else:
            self._play_selected(path)

    def _toggle_preview(self):
        path = self._selected_preset()
        if self._is_playing(path, self.playback.preview_pending, self.mixer.preview_clips):
            self._stop_preset(path, mixed=False)
        else:
            self._preview_selected(path)

    def _stop_preset(self, path, *, mixed=True, preview=True):
        was_mixed = mixed and (path in self.playback.pending or path in self.mixer.clips)
        self.playback.stop({path}, mixed=mixed, preview=preview)
        if was_mixed and not self.playback.pending and not self.mixer.clips:
            self.playback_status.set('已停止播放')
        self._update_play_buttons()

    def _preview_selected(self, path=None, *, source=None, hotkey=False):
        path = path or self._selected_preset()
        if path is None:
            return
        if self.preview_device is None:
            messagebox.showinfo('找不到试听设备', '请连接耳机或扬声器，设备列表将自动刷新。', parent=self.root)
            return
        self.playback.request(path, self.preview_device.sample_rate, parallel=self.parallel_playback.get(),
                              preview=True, source=source, hotkey=hotkey)
        self._schedule_playback()
        self._update_play_buttons()

    def _refresh_preset_progress(self):
        progress = {}
        for clips in (self.mixer.preview_clips, self.mixer.clips):
            for path, clip in clips.items():
                index = self.preset_indices.get(path)
                position = clip.position
                if index is not None and position < len(clip.samples):
                    progress[index] = position / len(clip.samples)
        self.preset_list.set_progress(progress)

    def _update_play_buttons(self):
        self._refresh_preset_progress()
        path = self._selected_preset()
        self.remove_button.configure(state='normal' if path is not None else 'disabled')
        can_play = path is not None and self.mixer.stream is not None
        playing = self._is_playing(path, self.playback.pending, self.mixer.clips)
        self.play_button.configure(text='停止播放' if playing else '播放选中',
                                   state='normal' if can_play else 'disabled')
        previewing = self._is_playing(path, self.playback.preview_pending, self.mixer.preview_clips)
        self.preview_button.configure(text='停止试听' if previewing else '试听',
                                      state='normal' if previewing or path is not None else 'disabled')

    def _schedule_playback(self, *, retry=False):
        if self.playback_id is None and not self.closed and (self.playback.pending or self.playback.preview_pending):
            # Check once after the triggering event, then only while a decode is pending.
            if retry:
                self.playback_id = self.root.after(6, self._process_playback)
            else:
                self.playback_id = self.root.after_idle(self._process_playback)

    def _process_playback(self):
        for path, samples in self.playback.ready(self.playback.preview_pending):
            error = samples if isinstance(samples, Exception) else None
            if error is None:
                try:
                    loop = path in self.playback.hotkey_previews and self.loop.get()
                    self.mixer.play_preview(path, samples, self.preview_device, loop=loop)
                except sd.PortAudioError as stream_error:
                    error = stream_error
            self._update_play_buttons()
            if error is not None:
                messagebox.showerror('无法试听', f'{path.name}\n\n{error}', parent=self.root)
        for path, loaded in self.playback.ready(self.playback.pending):
            if isinstance(loaded, Exception):
                self.playback_status.set(f'无法读取 · {path.name}')
                self._update_play_buttons()
                messagebox.showerror('音频读取失败', f'{path.name}\n\n{loaded}', parent=self.root)
                continue
            self.mixer.play(path, loaded, self.loop.get())
            self._update_play_buttons()

        self.playback_id = None
        self._schedule_playback(retry=True)

    def _poll_preview(self):
        if self.mixer.preview_stream is not None:
            previews = self.mixer.preview_clips
            for path, clip in previews.items():
                if getattr(clip, 'error', None):
                    self.playback_status.set(f'试听中断 · {path.name} · {clip.error}')
            if any(clip.finished for clip in previews.values()):
                self.mixer.preview_clips = {path: clip for path, clip in previews.items() if not clip.finished}
                self._update_play_buttons()
            try:
                active = self.mixer.preview_stream.active
            except sd.PortAudioError:
                active = False
            if not active or not (self.mixer.preview_clips or self.playback.preview_pending):
                self.mixer.stop_preview()
                self._update_play_buttons()

    def _poll_playback(self):
        clips = self.mixer.clips
        finished = [path for path, clip in clips.items() if clip.finished]
        failure = next((f'{path.name} · {clips[path].error}' for path in finished
                        if getattr(clips[path], 'error', None)), None)
        if finished:
            self.mixer.clips = clips = {path: clip for path, clip in clips.items() if path not in finished}
            self._update_play_buttons()
        if failure:
            self.playback_status.set(f'播放中断 · {failure}')
        elif len(clips) > 1:
            self.playback_status.set(f'正在并行播放 {len(clips)} 段音频')
        elif clips:
            path, clip = next(iter(clips.items()))
            label = '循环播放' if clip.loop else '正在播放'
            self.playback_status.set(f'{label} · {path.name}  {clip.position / len(clip.samples):.0%}')
        elif finished and not self.playback.pending:
            self.playback_status.set(f'播放完毕 · {finished[-1].name}')

    def _tick(self):
        self._poll_tray()
        if self.closed:
            return
        now = monotonic()
        if self.theme_mode == 'system' and now >= self.next_theme_check:
            self.next_theme_check = now + 1
            self._update_theme()
        # Do not move rows under the pointer while the dropdown is open.
        if (not self.mic_box.instate(['pressed']) and not self.output_box.instate(['pressed'])
                and self.device_watch.poll(now, self.mixer.stream is not None)):
            self._refresh_devices()
        if self.audio_watcher.changed(now):
            files = self._read_audio_directory()
            if files != self.folder_presets:
                self.folder_presets = files
                self._refresh_presets()
        if self.mixer.stream is not None:
            try:
                active = self.mixer.stream.active
            except sd.PortAudioError:
                active = False
            if not active:
                self._stop_mixer()
                self.playback_status.set('音频流已中断。检查设备后可重新开启混音。')
        self._poll_audio_options()
        self._poll_update_check()
        self._poll_preview()
        if self.audio_library is not None:
            self.audio_library.poll()
        self._poll_playback()
        self._refresh_preset_progress()
        for meter, level in zip((self.mic_meter, self.out_meter), self.mixer.levels):
            meter.configure(value=max(0, 60 + 20 * math.log10(max(level, 0.001))))
        warning = self.monitor_warning if self.mixer.stream is not None else ''
        if self.mixer.stream is not None:
            if self.mixer.clipping_until > now:
                warning = '输出削波 · 请调低音量'
            elif self.mixer.glitch_until > now:
                warning = '设备缓冲中断'
        self.audio_warning.configure(text=warning)
        self.tick_id = self.root.after(60, self._tick)

    def _schedule_hotkeys(self):
        # Never re-enter Tcl from a Win32 subclass callback. Drain the queue
        # on the Tk event loop, and only while shortcuts are registered.
        if not self.closed and self.active_preset_hotkeys and self.hotkey_id is None:
            self.hotkey_id = self.root.after(6, self._poll_preset_hotkeys)

    def _poll_preset_hotkeys(self):
        self.hotkey_id = None
        if self.global_hotkeys is None:
            return
        self._schedule_hotkeys()
        pressed = self.global_hotkeys.take_pressed()
        if pressed and self.hotkey_window is not None and self.hotkey_window.recording:
            self.hotkey_window.record_hotkey(pressed[0])
            return
        if not pressed:
            return
        loop = self.loop.get()
        # In loop mode a pair of fast presses means start then stop, even in one poll.
        if not loop and not self.parallel_playback.get():
            pressed = pressed[-1:]
        for hotkey in pressed:
            path = self.active_preset_hotkeys.get(hotkey)
            if path is None:
                continue
            if loop and self._is_playing(path, self.playback.pending, self.mixer.clips):
                self._stop_preset(path, preview=False)
            elif (loop and path in self.playback.hotkey_previews
                  and self._is_playing(path, self.playback.preview_pending, self.mixer.preview_clips)):
                self._stop_preset(path, mixed=False)
            elif self.mixer.stream is None:
                self._preview_selected(path, hotkey=True)
            else:
                self._play_selected(path)

    def _change_update_preferences(self, _event=None):
        about = self.about_window
        selected_label = about.update_channel_box.get()
        channel = next(key for key, label in UPDATE_CHANNELS.items() if label == selected_label)
        if channel != self.update_channel:
            self.update_channel = channel
            about.update_status.set('')
            if self.update_check is not None and self.auto_check_updates.get():
                self.update_check = check_for_update_async(channel)
        if not self.auto_check_updates.get() and not self.manual_update_requested:
            self.update_check = None
        self._save_settings()

    def _check_update_manually(self):
        self.manual_update_requested = True
        self.about_window.update_status.set('正在检查更新…')
        self.about_window.update_button.configure(state='disabled')
        self.about_window.update_channel_box.configure(state='disabled')
        if self.update_check is None:
            self.update_check = check_for_update_async(self.update_channel)

    def _poll_update_check(self):
        if self.update_check is None:
            return
        try:
            result = self.update_check.get_nowait()
        except Empty:
            return
        self.update_check = None
        manual = self.manual_update_requested
        self.manual_update_requested = False
        if manual:
            about = self.about_window
            if about is not None and about.winfo_exists():
                about.update_button.configure(state='normal')
                about.update_channel_box.configure(state='readonly')
                if result.update is not None:
                    status = f'发现新版本 {result.update.version}。'
                elif result.error:
                    status = result.error
                else:
                    status = '当前没有适用的更新。'
                about.update_status.set(status)
        if result.update is not None:
            self.root.after_idle(self._offer_update, result.update, self.update_channel, manual)

    def _offer_update(self, update, channel, manual):
        if channel != self.update_channel or (not manual and not self.auto_check_updates.get()):
            return
        parent = self.about_window
        if parent is None or not parent.winfo_exists():
            parent = self.root
        if messagebox.askyesno('发现新版本', f'当前版本 {APP_VERSION}\n新版本 {update.version}\n\n打开 GitHub 下载页面吗？',
                               parent=parent):
            webbrowser.open(update.release_url)

    def _request_exit(self):
        if self.audio_library is not None and self.audio_library.downloading:
            if not messagebox.askyesno('音效正在下载', '退出 Z-Mixer 会中断剩余下载。确定退出吗？',
                                       default='no', parent=self.root):
                return
        self.close()

    def close(self):
        self.closed = True
        self.device_watch.close()
        self.tray.close()
        self.audio_watcher.close()
        self.root.after_cancel(self.tick_id)
        if self.playback_id is not None:
            self.root.after_cancel(self.playback_id)
        if self.hotkey_id is not None:
            self.root.after_cancel(self.hotkey_id)
        if self.global_hotkeys is not None:
            self.global_hotkeys.close()
        self._hide_audio_source_hint()
        self.playback.close()
        self.mixer.stream_pump.close()
        self._stop_mixer()
        self.mixer.reap_captures(timeout=0.5)
        self.sources.close()
        self._save_settings()
        self.root.destroy()


def copy_bundled_presets():
    bundled_audio = RESOURCE_DIRECTORY / 'audio'
    if AUDIO_DIRECTORY == bundled_audio or AUDIO_DIRECTORY.exists():
        return
    with TemporaryDirectory(dir=AUDIO_DIRECTORY.parent) as staging:
        staged_audio = Path(staging) / 'audio'
        copytree(bundled_audio, staged_audio)
        try:
            staged_audio.rename(AUDIO_DIRECTORY)
        except FileExistsError:
            pass  # Another instance has already installed the presets.


def main():
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WINDOWS_APP_ID)
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    root.withdraw()
    try:
        copy_bundled_presets()
    except OSError as error:
        messagebox.showerror('无法解包预设音频', f'请将程序放在可写入的目录。\n\n{error}', parent=root)
        root.destroy()
        return
    try:
        MixerWindow(root)
    except sd.PortAudioError as error:
        messagebox.showerror('无法初始化音频', str(error), parent=root)
        root.destroy()
    else:
        root.mainloop()


if __name__ == '__main__':
    main()
