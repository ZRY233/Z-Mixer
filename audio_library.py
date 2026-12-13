from io import BytesIO
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import ttk
from urllib.error import HTTPError, URLError
import webbrowser

from audio_catalog import AUDIO_WEBSITE, add_sound, fetch_catalog, sound_bytes
from ui_theme import FONT


def _size_label(size):
    return f'{size / 1024:.1f} KB' if size < 1024 ** 2 else f'{size / 1024 ** 2:.1f} MB'


def _error_message(error):
    if isinstance(error, HTTPError):
        error.close()
        return f'音效库返回 HTTP {error.code}，请稍后重试。'
    if isinstance(error, (URLError, TimeoutError, ConnectionError)):
        return '无法连接音效库，请检查网络后重试。'
    return str(error)


class AudioLibraryWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.withdraw()
        self.app = app
        self.title('下点音频 · Z-Mixer')
        self.transient(app.root)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.bind('<Escape>', lambda _event: self.close())
        self.sounds = {}
        self.installed = {}
        self.preview = None
        self.cached = None
        self.job = None
        self.downloading = False
        self.hidden = False
        self.anchor = None

        panel = ttk.Frame(self, padding=16)
        panel.pack(fill='both', expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        header = ttk.Frame(panel)
        header.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        header.columnconfigure(2, weight=1)
        self.heading = ttk.Label(header, text='在线音效库', style='Section.TLabel')
        self.heading.grid(row=0, column=0, padx=(0, 16))
        ttk.Label(header, text='搜索', style='Muted.TLabel').grid(row=0, column=1, padx=(0, 6))
        self.query = tk.StringVar(self)
        search = ttk.Entry(header, textvariable=self.query, font=(FONT, 10), width=12)
        search.grid(row=0, column=2, sticky='ew')
        self.query.trace_add('write', self._filter)
        self.refresh_button = ttk.Button(header, text='刷新', width=0, command=self.refresh)
        self.refresh_button.grid(row=0, column=3, padx=8)
        ttk.Button(header, text='打开网页浏览', width=0, cursor='hand2',
                   command=lambda: webbrowser.open(AUDIO_WEBSITE + '/#library')).grid(row=0, column=4)

        frame = ttk.Frame(panel)
        frame.grid(row=1, column=0, sticky='nsew')
        columns = [('checked', '☐', 48), ('name', '音频名', 270), ('category', '分类', 108),
                   ('duration', '时长', 85), ('size', '文件大小', 110), ('local', '本机', 90)]
        self.table = ttk.Treeview(frame, columns=[key for key, *_ in columns], show='headings',
                                  selectmode='extended', height=11)
        for key, title, width in columns:
            anchor = 'w' if key == 'name' else 'center'
            self.table.heading(key, text=title, anchor=anchor)
            self.table.column(key, anchor=anchor, width=width, stretch=key == 'name')
        self.table.heading('checked', command=self._toggle_all)
        scroll = ttk.Scrollbar(frame, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.table.pack(fill='both', expand=True)
        self.table.bind('<<TreeviewSelect>>', self._selection_changed)
        self.table.bind('<Button-1>', self._click)
        self.table.bind('<Double-1>', self._double_click)
        self.table.bind('<Control-a>', self._select_all)
        self.table.bind('<space>', self._toggle_focused)
        self.table.bind('<Up>', self._move_focus)
        self.table.bind('<Down>', self._move_focus)
        self.table.bind('<Return>', lambda _event: self.toggle_preview())

        controls = ttk.Frame(panel)
        controls.grid(row=2, column=0, sticky='ew', pady=(12, 0))
        controls.columnconfigure(1, weight=1)
        self.play = ttk.Button(controls, text='试听', width=8, command=self.toggle_preview)
        self.play.grid(row=0, column=0)
        self.progress = ttk.Progressbar(controls, maximum=1)
        self.progress.grid(row=0, column=1, sticky='ew', padx=12)
        self.time = ttk.Label(controls, text='—', style='Muted.TLabel')
        self.time.grid(row=0, column=2, padx=(0, 14))
        self.add = ttk.Button(controls, text='一键添加', width=9, command=self.add_selected)
        self.add.grid(row=0, column=3)
        self.status = ttk.Label(panel, style='Muted.TLabel', width=1)
        self.status.grid(row=3, column=0, sticky='ew', pady=(8, 0))

        self.update_idletasks()
        width, height = self.winfo_reqwidth(), self.winfo_reqheight()
        self.minsize(max(560, header.winfo_reqwidth() + 56), 330)
        left = max(0, (self.winfo_screenwidth() - width) // 2)
        top = max(0, (self.winfo_screenheight() - height) // 2)
        self.geometry(f'{width}x{height}+{left}+{top}')
        self.deiconify()
        self.refresh()

    def _run(self, message, work, done):
        results = SimpleQueue()

        def worker():
            try:
                results.put(work())
            except Exception as error:
                results.put(error)

        self.job = results, done
        self.status.configure(text=message)
        self._controls()
        Thread(target=worker, daemon=True).start()

    def poll(self):
        if self.downloading:
            self._poll_download()
        elif self.job:
            results, done = self.job
            try:
                result = results.get_nowait()
            except Empty:
                pass
            else:
                self.job = None
                if isinstance(result, Exception):
                    self.status.configure(text=_error_message(result))
                else:
                    done(result)
                self._controls()
        if self.preview is not None:
            clip = self.app.mixer.preview_clips.get(self.preview)
            if clip is not None:
                self._progress(self.preview, clip.position / len(clip.samples))
            elif self.preview not in self.app.playback.preview_pending:
                self.preview = None
                self._controls()

    def refresh(self):
        self._stop_preview()
        directory = self.app.audio_directory
        self._run('正在获取音效清单…', lambda: fetch_catalog(directory), self._loaded)

    def _loaded(self, result):
        sounds, self.installed = result
        self.sounds = {sound.file: sound for sound in sounds}
        self._filter()

    def presets_removed(self, paths):
        if paths.intersection(self.installed.values()):
            self.installed = {key: path for key, path in self.installed.items() if path not in paths}
            self._filter()

    def _filter(self, *_args):
        selected = set(self.table.selection())
        focus = self.table.focus()
        terms = self.query.get().casefold().split()
        self.table.delete(*self.table.get_children())
        for sound in self.sounds.values():
            text = f'{sound.name} {sound.file} {sound.category}'.casefold()
            if not all(term in text for term in terms):
                continue
            local = '已添加' if sound.sha256 in self.installed else '未添加'
            self.table.insert('', 'end', iid=sound.file, values=(
                '☐', sound.name, sound.category, f'{sound.duration:.1f} 秒', _size_label(sound.size), local))
        rows = self.table.get_children()
        self.heading.configure(text=f'在线音效库 · {len(rows)}')
        if rows:
            visible = [row for row in rows if row in selected]
            if visible:
                self.table.selection_set(visible)
            focus = focus if focus in rows else (visible or rows)[0]
            self.table.focus(focus)
            self.table.see(focus)
        self.anchor = None
        self._selection_changed()

    def _select_row(self, row, *, extend=False, toggle=False):
        table = self.table
        if extend:
            self.anchor = self.anchor or table.focus() or row
            start, end = sorted((table.index(self.anchor), table.index(row)))
            select = table.selection_add if toggle else table.selection_set
            select(table.get_children()[start:end + 1])
        else:
            self.anchor = row
            if toggle:
                table.selection_toggle(row)
            else:
                table.selection_set(row)
        table.focus(row)
        table.see(row)

    def _click(self, event):
        if self.table.identify_region(event.x, event.y) != 'cell':
            return
        row = self.table.identify_row(event.y)
        if row:
            self.table.focus_set()
            shift, ctrl = bool(event.state & 0x1), bool(event.state & 0x4)
            checkbox = self.table.identify_column(event.x) == '#1'
            self._select_row(row, extend=shift, toggle=ctrl or (checkbox and not shift))
            return 'break'

    def _move_focus(self, event):
        row = self.table.focus()
        if row:
            step = self.table.prev if event.keysym == 'Up' else self.table.next
            target = step(row) or row
            if event.state & 0x4 and not event.state & 0x1:
                self.table.focus(target)
                self.table.see(target)
            else:
                self._select_row(target, extend=bool(event.state & 0x1), toggle=bool(event.state & 0x4))
        return 'break'

    def _toggle_focused(self, _event):
        if self.table.focus():
            self._select_row(self.table.focus(), toggle=True)
        return 'break'

    def _select_all(self, _event=None):
        self.table.selection_set(self.table.get_children())
        return 'break'

    def _toggle_all(self):
        if len(self.table.selection()) == len(self.table.get_children()):
            self.table.selection_set(())
        else:
            self._select_all()

    def _selected(self):
        rows = self.table.selection()
        focus = self.table.focus()
        return self.sounds[focus if focus in rows else rows[0]] if rows else None

    def _to_add(self):
        unique = {}
        for row in self.table.selection():
            sound = self.sounds[row]
            if sound.sha256 not in self.installed:
                unique.setdefault(sound.sha256, sound)
        return list(unique.values())

    def _selection_changed(self, _event=None):
        selected = set(self.table.selection())
        rows = self.table.get_children()
        for row in rows:
            self.table.set(row, 'checked', '☑' if row in selected else '☐')
        check = '☐' if not selected else '☑' if len(selected) == len(rows) else '▣'
        self.table.heading('checked', text=check)
        sound = self._selected()
        if self.preview != sound:
            self._stop_preview()
        if not self.job:
            if not rows:
                text = '没有匹配的音效' if self.sounds else '暂无可下载的音效'
            elif not selected:
                text = '勾选音频或点击表头全选 · Shift 连选 · Ctrl 多选 · 双击试听'
            elif len(selected) > 1:
                text = f'已选 {len(selected)} 段 · 待添加 {len(self._to_add())} 段 · 试听当前项：{sound.name}'
            elif sound.sha256 in self.installed:
                text = f'已添加 · {self.installed[sound.sha256].name}'
            else:
                text = f'{sound.file}  ·  保存到 audio，同名文件自动加序号'
            self.status.configure(text=text)
        self._controls()

    def _controls(self):
        sound = self._selected()
        ready = sound is not None and not self.job
        self.refresh_button.configure(state='disabled' if self.job else 'normal')
        count = len(self._to_add())
        self.add.configure(text=f'添加 {count} 段' if count > 1 else '一键添加',
                           state='normal' if count and not self.job else 'disabled')
        self.play.configure(text='停止试听' if self.preview else '试听',
                            state='normal' if ready or self.preview else 'disabled')
        if not self.preview:
            self._progress(sound, 0)

    def _progress(self, sound, fraction):
        self.progress.configure(value=fraction)
        label = f'{fraction * sound.duration:.1f} / {sound.duration:.1f} 秒' if sound else '—'
        self.time.configure(text=label)

    def _double_click(self, event):
        if self.table.identify_region(event.x, event.y) == 'cell':
            if self.table.identify_column(event.x) == '#1' or event.state & 0x5:
                return self._click(event)
            self.toggle_preview()
            return 'break'

    def _stop_preview(self):
        if self.preview is not None:
            self.app._stop_preset(self.preview, mixed=False)
            self.preview = None

    def toggle_preview(self):
        if self.preview:
            self._stop_preview()
            self._controls()
            return
        sound = self._selected()
        if sound is None or self.job:
            return
        if self.app.preview_device is None:
            self.status.configure(text='未找到试听设备，请连接耳机或扬声器，设备列表将自动刷新。')
            return
        local = self.installed.get(sound.sha256)

        def start(data):
            self.cached = sound, data
            self._selection_changed()
            if self._selected() == sound:
                self.preview = sound
                self.app._preview_selected(sound, source=BytesIO(data))

        if self.cached and self.cached[0] == sound:
            start(self.cached[1])
            self._controls()
        else:
            self._run(f'正在准备试听 · {sound.name}', lambda: sound_bytes(sound, local), start)

    def add_selected(self):
        sounds = self._to_add()
        if not sounds or self.job:
            return
        directory = self.app.audio_directory
        cached = self.cached
        # A single worker owns the batch. Its progress never depends on a Tk callback.
        events = SimpleQueue()
        self.job = events
        self.downloading = True
        self.status.configure(text=f'正在添加 0/{len(sounds)}')
        self._controls()

        def download():
            failed = 0
            first_error = ''
            for index, sound in enumerate(sounds, 1):
                try:
                    data = cached[1] if cached and cached[0] == sound else sound_bytes(sound)
                    path = add_sound(directory, sound, data)
                except Exception as error:
                    failed += 1
                    message = _error_message(error)
                    if not first_error:
                        first_error = f'{sound.name} · {message}'
                    path = None
                events.put((index, len(sounds), sound, path, failed, first_error))

        Thread(target=download, name='Z-Mixer downloads', daemon=True).start()

    def _poll_download(self):
        while True:
            try:
                index, total, sound, path, failed, first_error = self.job.get_nowait()
            except Empty:
                return
            if path is not None:
                self.installed[sound.sha256] = path
                for row in self.table.get_children():
                    if self.sounds[row].sha256 == sound.sha256:
                        self.table.set(row, 'local', '已添加')
            if index < total:
                self.status.configure(text=f'正在添加 {index}/{total} · {sound.name}')
                continue
            self.downloading = False
            self.job = None
            count = total - failed
            if count:
                self.app.folder_presets = self.app._read_audio_directory()
                self.app._refresh_presets()
            message = f'已添加 {count} 段音频'
            if failed:
                message += f'，失败 {failed} 段 · {first_error}'
            self.status.configure(text=message)
            self._controls()
            if self.hidden:
                self.app.playback_status.set(message)
                self.close()
            return

    def close(self):
        self._stop_preview()
        if self.downloading:
            self.hidden = True
            self.withdraw()
            self.app.playback_status.set('音效正在后台添加，可重新打开「下点音频」查看进度')
            return
        self.app.audio_library = None
        self.destroy()
