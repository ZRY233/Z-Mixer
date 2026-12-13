import ctypes
import json
import math
import os
from pathlib import Path
from queue import Empty, SimpleQueue
from shutil import copytree
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, font, messagebox, ttk
import webbrowser

import sounddevice as sd

from app_info import APP_NAME, APP_VERSION, REPOSITORY, REPOSITORY_URL
from audio_catalog import AUDIO_SUFFIXES
from audio_library import AudioLibraryWindow
from mixer import Mixer, audio_devices, load_clip, preview_output_device
from preset_grid import PresetGrid
from preset_hotkeys import GlobalHotkeys, Hotkey, HotkeyWindow
from process_activity import VisibleProcessActivity
from process_picker import ProcessPicker
from recycle_bin import recycle_file
from ui_theme import THEME_LABELS, set_title_bar_mode, setup_styles, system_prefers_dark
from update_checker import check_for_update_async
from windows_apps import AudioTarget, running_audio_apps


WINDOWS_APP_ID = 'ZRY233.ZMixer'
AUTHOR_WEBSITE = 'https://zhangruiyang.top'
RESOURCE_DIRECTORY = Path(__file__).resolve().parent
APP_ICON = RESOURCE_DIRECTORY / 'assets' / 'Z-Mixer.ico'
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


def read_clip_async(path, sample_rate):
    result = SimpleQueue()

    def read_audio():
        try:
            result.put(load_clip(path, sample_rate))
        except Exception as error:
            result.put(error)

    Thread(target=read_audio, daemon=True).start()
    return result


class MixerWindow:
    def __init__(self, root, settings_path=SETTINGS, audio_directory=AUDIO_DIRECTORY):
        self.root = root
        self.settings_path = settings_path
        self.audio_directory = audio_directory
        self.mixer = Mixer()
        self.pending = {}
        self.preview_pending = {}
        self.audio_targets = {}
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
        self.folder_presets = []
        self.folder_presets = self._read_audio_directory()
        self.global_hotkeys = None
        self.hotkey_window = None
        self.active_preset_hotkeys = {}
        self.next_audio_scan = monotonic() + 1
        self.next_theme_check = monotonic() + 1

        self.settings_error = ''
        self.invalid_settings = None
        saved, create_settings = self._read_settings()
        self.auto_check_updates = tk.BooleanVar(root, value=saved.get('auto_check_updates') is not False)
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
        self.mic_volume = tk.DoubleVar(value=self._saved_volume(saved, 'mic_volume', 100))
        self.clip_volume = tk.DoubleVar(value=self._saved_volume(saved, 'clip_volume', 65))
        self.system_volume = tk.DoubleVar(value=self._saved_volume(saved, 'system_volume', 75))
        self.mute = tk.BooleanVar(value=saved.get('mute') is True)
        self.loop = tk.BooleanVar(value=saved.get('loop') is True)
        self.parallel_playback = tk.BooleanVar(value=saved.get('parallel_playback') is True)
        self.filenames_only = tk.BooleanVar(value=saved.get('filenames_only') is True)
        self.input_spec_collapsed = saved.get('input_spec_collapsed') is not False
        remembered_sources = saved.get('system_audio_sources')
        self.saved_system_sources = {'enabled': False, 'mode': 'none', 'programs': []}
        if isinstance(remembered_sources, dict):
            self.saved_system_sources.update(remembered_sources)
        self.use_system_audio = tk.BooleanVar(value=self.saved_system_sources['enabled'] is True)
        self.capture_all_system_audio = self.saved_system_sources['mode'] == 'all'
        self._load_configured_audio_targets()
        self.use_monitor = tk.BooleanVar(value=saved.get('monitor') is True)
        self.monitor_checks = [(label, key, tk.BooleanVar(value=saved.get(key, default) is True))
                               for label, key, default in MONITOR_OPTIONS]
        self.routing_help = tk.StringVar()
        self.playback_status = tk.StringVar(value='支持 WAV、MP3、FLAC、OGG 和 AIFF')
        self.inputs, self.outputs, default_input, default_output = audio_devices()
        self.preview_device = preview_output_device(self.outputs, default_output)
        self.destination_names = {device.name.casefold(): device.name for device in self.inputs}

        root.title(APP_NAME)
        root.iconbitmap(str(APP_ICON))
        root.iconbitmap(default=str(APP_ICON))
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.withdraw()
        setup_styles(root, self.dark_theme)
        root.bind('<Map>', self._style_window_title_bar, add='+')
        root.bind_class('Toplevel', '<Map>', self._style_window_title_bar, add='+')
        self._build()
        self._select_initial_devices(saved, default_input)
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
        self._tick()
        if self.settings_error:
            messagebox.showwarning('无法重建配置', f'本次启动使用默认设置。\n\n{self.settings_error}',
                                   parent=root)
        elif create_settings:
            self._save_settings()
        if self.auto_check_updates.get():
            self.update_check = check_for_update_async(self.update_channel)

    def _read_settings(self):
        source = self.settings_path
        missing = False
        try:
            raw = source.read_bytes()
        except FileNotFoundError:
            if source != SETTINGS:
                return {}, True
            missing = True
            source = LEGACY_SETTINGS
            try:
                raw = source.read_bytes()
            except OSError:
                return {}, True
        except OSError as error:
            self.settings_error = str(error)
            return {}, True

        try:
            saved = json.loads(raw.decode('utf-8-sig'))
            if not isinstance(saved, dict):
                raise ValueError('配置文件最外层应为 JSON 对象。')
        except ValueError:
            if source == self.settings_path:
                self.invalid_settings = raw
            return {}, True
        return saved, missing

    @staticmethod
    def _saved_volume(saved, key, default):
        value = saved.get(key)
        return value if type(value) in (int, float) and 0 <= value <= 100 else default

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
        self.mic_box = ttk.Combobox(routing, values=[device.name for device in self.inputs], state='readonly', width=20)
        self.output_box = ttk.Combobox(routing, values=[device.name for device in self.outputs], state='readonly', width=20)
        self.mic_box.grid(row=1, column=0, sticky='ew', pady=(5, 5), padx=(0, 10))
        self.output_box.grid(row=1, column=1, sticky='ew', pady=(5, 5), padx=(10, 0))
        self.mic_box.bind('<<ComboboxSelected>>', self._update_input_channels)
        self.output_box.bind('<<ComboboxSelected>>', self._update_route)
        self.route_label = ttk.Label(routing, textvariable=self.routing_help, style='Muted.TLabel', wraplength=620)
        self.route_label.grid(row=2, column=0, columnspan=2, sticky='w')
        self.cable_button = ttk.Button(routing, text='获取虚拟声卡', command=lambda: webbrowser.open(CABLE_URL))
        self.cable_button.grid(row=2, column=1, sticky='e')
        self._build_input_spec(routing)

    def _build_mix_settings(self, parent):
        gains = ttk.Frame(parent, padding=(16, 10), style='Card.TFrame')
        gains.grid(row=2, column=0, sticky='ew', pady=(0, 10))
        gains.columnconfigure((0, 1, 2), weight=1, uniform='gain')
        self.mic_amount = self._gain_control(gains, 0, '麦克风音量', self.mic_volume, (0, 10), mic=True)
        self.clip_amount = self._gain_control(gains, 1, '预设音量', self.clip_volume, 5)
        self.system_amount = self._gain_control(gains, 2, '系统音量', self.system_volume, (10, 0))
        self._build_audio_options(gains)

    def _open_audio_library(self):
        if self.audio_library is None:
            self.audio_library = AudioLibraryWindow(self)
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
        scrollbar = ttk.Scrollbar(table, orient='vertical', command=self.preset_list.yview)
        scrollbar.grid(row=1, column=1, sticky='ns')
        self.preset_list.configure(yscrollcommand=scrollbar.set)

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
                        command=self._apply_audio_options).pack(side='left', padx=(0, 10))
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
        apps.extend(target.app for pid, target in self.audio_targets.items() if pid not in listed and target.alive)
        matched, unavailable = self._match_configured_audio_sources(apps)
        selected = self.audio_targets.keys() | matched.keys()
        ProcessPicker(self.audio_source_button, apps, selected, self.capture_all_system_audio,
                      self._select_audio_apps, unavailable=unavailable)

    def _load_configured_audio_targets(self):
        if self.saved_system_sources['mode'] != 'processes' or not self.saved_system_sources['programs']:
            return
        try:
            apps = running_audio_apps()
        except OSError:
            return
        matched, _unavailable = self._match_configured_audio_sources(apps)
        for pid, app in matched.items():
            try:
                self.audio_targets[pid] = AudioTarget(app)
            except OSError:
                continue

    def _match_configured_audio_sources(self, apps):
        programs = self.saved_system_sources['programs']
        matched = {}
        unavailable = []
        if self.saved_system_sources['mode'] != 'processes' or not isinstance(programs, list):
            return matched, unavailable

        by_identity = {}
        for program in programs:
            if not isinstance(program, dict):
                continue
            path = program.get('path')
            exe = program.get('executable')
            if isinstance(path, str) and path:
                identity = ('path', os.path.normcase(path))
            elif isinstance(exe, str) and exe:
                identity = ('name', exe.casefold())
            else:
                continue
            by_identity.setdefault(identity, []).append(program)

        for (kind, identity), group in by_identity.items():
            candidates = [app for app in apps if (
                os.path.normcase(app.executable_path) if kind == 'path' else app.executable.casefold()
            ) == identity]
            for program in group:
                matches = candidates
                if (len(candidates) > 1 or len(group) > 1) and program.get('title'):
                    matches = [app for app in candidates if app.title == program['title']]
                if len(matches) == 1 and matches[0].pid not in matched:
                    matched[matches[0].pid] = matches[0]
                else:
                    unavailable.append(program)
        return matched, unavailable

    def _update_audio_source_button(self):
        if self.audio_source_hint is not None:
            self._hide_audio_source_hint()
            self._show_audio_source_hint()
        if self.capture_all_system_audio:
            label = ALL_SYSTEM_AUDIO
        elif len(self.audio_targets) == 1:
            label = next(iter(self.audio_targets.values())).app.executable
        elif self.audio_targets:
            label = f'{len(self.audio_targets)} 个进程'
        elif self.saved_system_sources['mode'] == 'processes' and self.saved_system_sources['programs']:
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
            target = self.audio_targets.get(pid)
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
        previous = self.audio_targets
        targets = {}
        failures = []
        chosen_apps = () if capture_all else apps
        for app in chosen_apps:
            target = previous.get(app.pid)
            if target is not None and target.alive and target.app.created == app.created:
                target.app = app
                targets[app.pid] = target
                continue
            try:
                targets[app.pid] = AudioTarget(app)
            except OSError as error:
                failures.append(f'{app.executable} · {error}')
        self.audio_targets = targets
        self.capture_all_system_audio = capture_all
        programs = [{'executable': app.executable, 'path': app.executable_path, 'title': app.title}
                    for app in chosen_apps]
        if not capture_all:
            programs.extend(unavailable)
        mode = 'all' if capture_all else ('processes' if programs else 'none')
        self.saved_system_sources['mode'] = mode
        self.saved_system_sources['programs'] = programs
        self._sync_system_audio()
        self._update_audio_source_button()
        for pid, target in previous.items():
            if targets.get(pid) is not target:
                target.close()
        self._save_settings()
        if failures:
            messagebox.showerror('部分进程无法选择', '\n'.join(failures), parent=self.root)

    def _change_system_audio_enabled(self):
        self.saved_system_sources['enabled'] = self.use_system_audio.get()
        self._apply_audio_options()
        self._save_settings()

    def _update_input_channels(self, _event=None):
        index = self.mic_box.current()
        choices = tuple(INPUT_CHANNELS) if index >= 0 and self.inputs[index].channels >= 2 else ('自动', '单声道')
        self.channels_box.configure(values=choices)
        if self.channels_box.current() < 0:
            self.channels_box.current(0)
        self._update_input_spec_summary()

    def _gain_control(self, parent, column, title, variable, padx, mic=False):
        group = ttk.Frame(parent)
        group.grid(row=0, column=column, sticky='ew', padx=padx)
        group.columnconfigure(0, weight=1)
        ttk.Label(group, text=title).grid(row=0, column=0, sticky='w')
        if mic:
            ttk.Checkbutton(group, text='静音', variable=self.mute, command=self._set_gains).grid(
                row=0, column=1, padx=(0, 10))
        value = ttk.Label(group, style='Muted.TLabel')
        value.grid(row=0, column=2, sticky='e')
        ttk.Scale(group, from_=0, to=100, variable=variable, command=self._set_gains).grid(
            row=1, column=0, columnspan=3, sticky='ew', pady=(4, 2))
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

    def _select_initial_devices(self, saved, default_input):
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
            selected = next((device for device in devices if device.name == saved.get(key)), default)
            if selected is not None:
                box.current(devices.index(selected))
        self._update_route()

    def _update_route(self, _event=None):
        output_index = self.output_box.current()
        destination = self._target_name(self.outputs[output_index]) if output_index >= 0 else None
        if not self.inputs:
            help_text = '未找到麦克风。接好设备后重新启动本程序。'
        elif output_index < 0:
            help_text = '请选择虚拟声卡的播放端。安装声卡后需重新启动本程序。'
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
        self.mixer.system_gain = self.system_volume.get() / 100
        self.mic_amount.configure(text='已静音' if self.mute.get() else f'{self.mic_volume.get():.0f}%')
        self.clip_amount.configure(text=f'{self.clip_volume.get():.0f}%')
        self.system_amount.configure(text=f'{self.system_volume.get():.0f}%')

    def _apply_audio_options(self, _event=None):
        sources = tuple(variable.get() for _label, _key, variable in self.monitor_checks)
        self.mixer.monitor_sources = sources
        if self.mixer.stream is None:
            return

        self._sync_system_audio()

        if not self.use_monitor.get() or not any(sources):
            self.mixer.stop_monitor()
        elif self.preview_device is None:
            self._monitor_error('请连接本机耳机或扬声器，然后重新打开工具。')
        elif self.mixer.stream.device[1] == self.preview_device.index:
            if not all(sources):
                self._monitor_error('混音已直接播放到本机设备。要单独选择监听来源，请将混音输出选为虚拟扬声器。')
        elif self.mixer.monitor_stream is None:
            try:
                self.mixer.start_monitor(self.preview_device)
            except sd.PortAudioError as error:
                self._monitor_error(str(error))

    def _sync_system_audio(self):
        if self.mixer.stream is None:
            return
        process_ids = ()
        if self.use_system_audio.get():
            if self.capture_all_system_audio:
                process_ids = (None,)
            else:
                running = {pid: target.app for pid, target in self.audio_targets.items() if target.alive}
                process_ids = tuple(pid for pid, app in running.items() if not any(
                    parent in running and running[parent].created <= app.created for parent in app.ancestors
                ))
        self.mixer.set_system_audio(process_ids)

    def _monitor_error(self, description):
        self.mixer.stop_monitor()
        self.use_monitor.set(False)
        messagebox.showerror('无法开启本机监听', description, parent=self.root)

    def _poll_audio_options(self):
        errors = {pid: source.capture.error for pid, source in self.mixer.system_inputs.items() if source.capture.error}
        removed = {pid: target for pid, target in self.audio_targets.items() if pid in errors or not target.alive}
        if removed or errors:
            for pid in removed:
                self.audio_targets.pop(pid)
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
                self._monitor_error('监听设备已断开或不可用。')

    def _set_loop(self):
        for clip in self.mixer.clips.values():
            clip.loop = self.loop.get()

    def _set_parallel(self):
        if not self.parallel_playback.get():
            self.mixer.clips, self.pending = self._single_playback(self.mixer.clips, self.pending)
            self.mixer.preview_clips, self.preview_pending = self._single_playback(
                self.mixer.preview_clips, self.preview_pending)
            self._update_play_buttons()
        self._save_settings()

    @staticmethod
    def _single_playback(clips, pending):
        if pending:
            path = next(reversed(pending))
            return {}, {path: pending[path]}
        if clips:
            path = next(reversed(clips))
            return {path: clips[path]}, {}
        return {}, {}

    def _save_settings(self):
        if self.settings_error:
            return False
        data = {
            'microphone': self.mic_box.get(), 'output': self.output_box.get(),
            'input_rate': INPUT_RATES[self.rate_box.get()],
            'input_channels': INPUT_CHANNELS[self.channels_box.get()],
            'input_dtype': INPUT_FORMATS[self.depth_box.get()],
            'input_spec_collapsed': self.input_spec_collapsed,
            'mic_volume': self.mic_volume.get(), 'clip_volume': self.clip_volume.get(),
            'system_volume': self.system_volume.get(),
            'system_audio_sources': self.saved_system_sources,
            'monitor': self.use_monitor.get(),
            'filenames_only': self.filenames_only.get(),
            'theme': self.theme_mode,
            'parallel_playback': self.parallel_playback.get(),
            'auto_check_updates': self.auto_check_updates.get(),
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
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.settings_path.with_suffix(f'.{os.getpid()}.tmp')
            temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            if self.invalid_settings is not None:
                with NamedTemporaryFile(dir=self.settings_path.parent, prefix=f'{self.settings_path.stem}.invalid-',
                                        suffix=self.settings_path.suffix, delete=False) as backup:
                    backup.write(self.invalid_settings)
                self.invalid_settings = None
            temporary.replace(self.settings_path)
        except OSError as error:
            messagebox.showwarning('设置保存失败', str(error), parent=self.root)
            return False
        return True

    def _is_folder_audio(self, path):
        return path.parent == self.audio_directory and path.suffix.lower() in AUDIO_SUFFIXES

    def _read_audio_directory(self):
        try:
            files = [path for path in self.audio_directory.iterdir() if self._is_folder_audio(path) and path.is_file()]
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
        previous_index = self.presets.index(previous) if previous is not None else 0
        selected = selected or previous
        previous_paths = set(self.presets)
        self.presets = self.folder_presets + self.manual_presets
        self.preset_indices = {path: index for index, path in enumerate(self.presets)}
        removed = previous_paths.difference(self.presets)
        if removed:
            for path in removed:
                self.pending.pop(path, None)
                self.preview_pending.pop(path, None)
            self.mixer.clips = {path: clip for path, clip in self.mixer.clips.items() if path not in removed}
            self.mixer.preview_clips = {path: clip for path, clip in self.mixer.preview_clips.items()
                                        if path not in removed}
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
            try:
                recycle_file(path)
            except OSError as error:
                messagebox.showerror('无法移到回收站', str(error), parent=self.root)
                return
        if external:
            self.manual_presets.remove(path)
        else:
            self.folder_presets = self._read_audio_directory()
        self._stop_preset(path)
        self.preset_hotkeys.pop(path, None)
        self._refresh_presets()
        self._save_settings()

    def _set_running(self, running):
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
            self.mixer.start(
                microphone, output,
                sample_rate=INPUT_RATES[self.rate_box.get()],
                input_channels=INPUT_CHANNELS[self.channels_box.get()],
                input_dtype=INPUT_FORMATS[self.depth_box.get()],
            )
        except sd.PortAudioError as error:
            messagebox.showerror('无法开启混音',
                                 f'请检查音频设备和麦克风权限，或恢复自动采样率、自动声道后重试。\n\n{error}',
                                 parent=self.root)
            return
        self._set_running(True)
        self._apply_audio_options()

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
        if not self.parallel_playback.get():
            self.mixer.clips = {}
            self.pending.clear()
        self.playback_status.set(f'正在读取 · {path.name}')
        sample_rate = int(self.mixer.stream.samplerate)
        self.pending.pop(path, None)
        self.pending[path] = read_clip_async(path, sample_rate)
        self._update_play_buttons()

    def _stop_playback(self):
        self.pending.clear()
        self.mixer.clips = {}
        self.playback_status.set('已停止播放' if self.presets else '支持 WAV、MP3、FLAC、OGG 和 AIFF')
        self._update_play_buttons()

    @staticmethod
    def _is_playing(path, pending, clips):
        clip = clips.get(path)
        return path in pending or (clip is not None and not clip.finished)

    def _toggle_playback(self):
        path = self._selected_preset()
        if self._is_playing(path, self.pending, self.mixer.clips):
            self._stop_preset(path, preview=False)
        else:
            self._play_selected(path)

    def _toggle_preview(self):
        path = self._selected_preset()
        if self._is_playing(path, self.preview_pending, self.mixer.preview_clips):
            self._stop_preset(path, mixed=False)
        else:
            self._preview_selected(path)

    def _stop_preset(self, path, *, mixed=True, preview=True):
        if mixed and (path in self.pending or path in self.mixer.clips):
            self.pending.pop(path, None)
            self.mixer.clips = {item: clip for item, clip in self.mixer.clips.items() if item != path}
            if not self.pending and not self.mixer.clips:
                self.playback_status.set('已停止播放')
        if preview and (path in self.preview_pending or path in self.mixer.preview_clips):
            self.preview_pending.pop(path, None)
            self.mixer.preview_clips = {item: clip for item, clip in self.mixer.preview_clips.items() if item != path}
            if not self.mixer.preview_clips:
                self.mixer.stop_preview()
        self._update_play_buttons()

    def _preview_selected(self, path=None, *, source=None):
        path = path or self._selected_preset()
        if path is None:
            return
        if self.preview_device is None:
            messagebox.showinfo('找不到试听设备', '请在 Windows 中连接耳机或扬声器，再重新打开工具。', parent=self.root)
            return
        if not self.parallel_playback.get():
            self.mixer.stop_preview()
            self.preview_pending.clear()
        self.preview_pending.pop(path, None)
        self.preview_pending[path] = read_clip_async(source if source is not None else path,
                                                     self.preview_device.sample_rate)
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
        playing = self._is_playing(path, self.pending, self.mixer.clips)
        self.play_button.configure(text='停止播放' if playing else '播放选中',
                                   state='normal' if can_play else 'disabled')
        previewing = self._is_playing(path, self.preview_pending, self.mixer.preview_clips)
        self.preview_button.configure(text='停止试听' if previewing else '试听',
                                      state='normal' if previewing or path is not None else 'disabled')

    @staticmethod
    def _decoded_presets(pending):
        for path, queue in tuple(pending.items()):
            try:
                samples = queue.get_nowait()
            except Empty:
                continue
            del pending[path]
            yield path, samples

    def _poll_preview(self):
        for path, samples in self._decoded_presets(self.preview_pending):
            error = samples if isinstance(samples, Exception) else None
            if error is None:
                try:
                    self.mixer.play_preview(path, samples, self.preview_device)
                except sd.PortAudioError as stream_error:
                    error = stream_error
            self._update_play_buttons()
            if error is not None:
                messagebox.showerror('无法试听', f'{path.name}\n\n{error}', parent=self.root)
        if self.mixer.preview_stream is not None:
            previews = self.mixer.preview_clips
            if any(clip.finished for clip in previews.values()):
                self.mixer.preview_clips = {path: clip for path, clip in previews.items() if not clip.finished}
                self._update_play_buttons()
            try:
                active = self.mixer.preview_stream.active
            except sd.PortAudioError:
                active = False
            if not active or not self.mixer.preview_clips:
                self.mixer.stop_preview()
                self._update_play_buttons()

    def _poll_playback(self):
        for path, loaded in self._decoded_presets(self.pending):
            if isinstance(loaded, Exception):
                self.playback_status.set(f'无法读取 · {path.name}')
                self._update_play_buttons()
                messagebox.showerror('音频读取失败', f'{path.name}\n\n{loaded}', parent=self.root)
                continue
            self.mixer.play(path, loaded, self.loop.get())
            self._update_play_buttons()

        clips = self.mixer.clips
        finished = [path for path, clip in clips.items() if clip.finished]
        if finished:
            self.mixer.clips = clips = {path: clip for path, clip in clips.items() if path not in finished}
            self._update_play_buttons()
        if len(clips) > 1:
            self.playback_status.set(f'正在并行播放 {len(clips)} 段音频')
        elif clips:
            path, clip = next(iter(clips.items()))
            label = '循环播放' if clip.loop else '正在播放'
            self.playback_status.set(f'{label} · {path.name}  {clip.position / len(clip.samples):.0%}')
        elif finished and not self.pending:
            self.playback_status.set(f'播放完毕 · {finished[-1].name}')

    def _tick(self):
        now = monotonic()
        if self.theme_mode == 'system' and now >= self.next_theme_check:
            self.next_theme_check = now + 1
            self._update_theme()
        if now >= self.next_audio_scan:
            self.next_audio_scan = now + 1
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
        self._poll_preset_hotkeys()
        self._poll_update_check()
        self._poll_preview()
        if self.audio_library is not None:
            self.audio_library.poll()
        self._poll_playback()
        self._refresh_preset_progress()
        for meter, level in zip((self.mic_meter, self.out_meter), self.mixer.levels):
            meter.configure(value=max(0, 60 + 20 * math.log10(max(level, 0.001))))
        warning = ''
        if self.mixer.stream is not None:
            if self.mixer.clipping_until > now:
                warning = '输出削波 · 请调低音量'
            elif self.mixer.glitch_until > now:
                warning = '设备缓冲中断'
        self.audio_warning.configure(text=warning)
        self.tick_id = self.root.after(60, self._tick)

    def _poll_preset_hotkeys(self):
        if self.global_hotkeys is None:
            return
        pressed = self.global_hotkeys.take_pressed()
        if pressed and self.hotkey_window is not None and self.hotkey_window.recording:
            self.hotkey_window.record_hotkey(pressed[0])
            return
        for hotkey in pressed:
            path = self.active_preset_hotkeys.get(hotkey)
            if path is not None:
                self._activate_preset(path)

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

    def close(self):
        self.root.after_cancel(self.tick_id)
        if self.global_hotkeys is not None:
            self.global_hotkeys.close()
        self._hide_audio_source_hint()
        self.preview_pending.clear()
        self.mixer.stop_preview()
        self._stop_mixer()
        for target in self.audio_targets.values():
            target.close()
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
