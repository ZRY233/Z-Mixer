from collections import deque
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from itertools import count
import tkinter as tk
from tkinter import ttk


MODIFIERS = {'Ctrl': 0x0002, 'Alt': 0x0001, 'Shift': 0x0004}
FUNCTION_KEYS = {f'F{number}': 0x6F + number for number in range(1, 25) if number != 12}
NUMPAD_KEYS = {f'Num{number}': 0x60 + number for number in range(10)}
KEYS = {
    'Left': 0x25, 'Up': 0x26, 'Right': 0x27, 'Down': 0x28,
    'Home': 0x24, 'End': 0x23, 'PageUp': 0x21, 'PageDown': 0x22,
    'Insert': 0x2D, 'Delete': 0x2E, 'Backspace': 0x08, 'Enter': 0x0D,
    'Space': 0x20, 'Tab': 0x09, 'Escape': 0x1B,
    **{key: ord(key) for key in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'},
    **FUNCTION_KEYS, **NUMPAD_KEYS,
    'NumMultiply': 0x6A, 'NumAdd': 0x6B, 'NumSubtract': 0x6D, 'NumDecimal': 0x6E, 'NumDivide': 0x6F,
    'Semicolon': 0xBA, 'Equals': 0xBB, 'Comma': 0xBC, 'Minus': 0xBD, 'Period': 0xBE,
    'Slash': 0xBF, 'Backtick': 0xC0, 'LeftBracket': 0xDB, 'Backslash': 0xDC,
    'RightBracket': 0xDD, 'Quote': 0xDE,
}
KEY_NAMES = {code: name for name, code in KEYS.items()}
ARROW_LABELS = {'Left': '← Left', 'Up': '↑ Up', 'Right': '→ Right', 'Down': '↓ Down'}
KEY_CHOICES = {ARROW_LABELS.get(key, key): key for key in KEYS}
# Modifier bits in a Tk KeyPress event on Windows.
TK_MODIFIERS = {'Ctrl': 0x0004, 'Alt': 0x20000, 'Shift': 0x0001}
MODIFIER_KEYS = {0x10, 0x11, 0x12, 0x5B, 0x5C, *range(0xA0, 0xA6)}
WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000


@dataclass(frozen=True)
class Hotkey:
    modifiers: int
    key: str

    @property
    def label(self):
        return '+'.join([*(name for name, flag in MODIFIERS.items() if self.modifiers & flag), self.key])

    @classmethod
    def parse(cls, value):
        if not isinstance(value, str):
            return None
        parts = [part.strip().casefold() for part in value.split('+')]
        key = next((name for name in KEYS if name.casefold() == parts[-1]), None)
        modifiers = {name.casefold(): flag for name, flag in MODIFIERS.items()}
        prefix = parts[:-1]
        if key is None or len(set(prefix)) != len(prefix) or any(part not in modifiers for part in prefix):
            return None
        return cls(sum(modifiers[part] for part in prefix), key)

    @classmethod
    def from_keypress(cls, event):
        key = KEY_NAMES.get(event.keycode)
        if key is not None:
            modifiers = sum(MODIFIERS[name] for name, mask in TK_MODIFIERS.items() if event.state & mask)
            return cls(modifiers, key)
        return None


class GlobalHotkeys:
    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.ids = count(1)
        self.registered = {}
        self.by_id = {}
        self.pressed = deque()
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        controls = ctypes.WinDLL('comctl32', use_last_error=True)
        handle = wintypes.HWND
        token = ctypes.c_size_t
        message_args = [handle, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        subclass_proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, *message_args, token, token)

        self._register = user32.RegisterHotKey
        self._register.argtypes = [handle, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        self._register.restype = wintypes.BOOL
        self._unregister = user32.UnregisterHotKey
        self._unregister.argtypes = [handle, ctypes.c_int]
        self._unregister.restype = wintypes.BOOL
        self._remove_subclass = controls.RemoveWindowSubclass
        self._remove_subclass.argtypes = [handle, subclass_proc, token]
        self._remove_subclass.restype = wintypes.BOOL
        self._forward = controls.DefSubclassProc
        self._forward.argtypes = message_args
        self._forward.restype = ctypes.c_ssize_t

        set_subclass = controls.SetWindowSubclass
        set_subclass.argtypes = [handle, subclass_proc, token, token]
        set_subclass.restype = wintypes.BOOL
        self.callback = subclass_proc(self._handle_message)
        if not set_subclass(hwnd, self.callback, 1, 0):
            raise OSError('无法启用全局快捷键')

    def _handle_message(self, hwnd, message, wparam, lparam, _identifier, _data):
        if message == WM_HOTKEY and wparam in self.by_id:
            self.pressed.append(self.by_id[wparam])
            return 0
        return self._forward(hwnd, message, wparam, lparam)

    def register(self, hotkey):
        if hotkey in self.registered:
            return
        identifier = next(self.ids)
        if not self._register(self.hwnd, identifier, hotkey.modifiers | MOD_NOREPEAT, KEYS[hotkey.key]):
            raise ctypes.WinError(ctypes.get_last_error())
        self.registered[hotkey] = identifier
        self.by_id[identifier] = hotkey

    def unregister(self, hotkey):
        identifier = self.registered.pop(hotkey)
        self._unregister(self.hwnd, identifier)
        del self.by_id[identifier]

    def take_pressed(self):
        pressed = list(self.pressed)
        self.pressed.clear()
        return pressed

    def close(self):
        for hotkey in tuple(self.registered):
            self.unregister(hotkey)
        self._remove_subclass(self.hwnd, self.callback, 1)


class HotkeyWindow(tk.Toplevel):
    PADDING = 14

    def __init__(self, parent, set_hotkey, on_close):
        super().__init__(parent)
        self.withdraw()
        self.title('预设音频快捷键')
        self.transient(parent)
        self.minsize(450, 280)
        self.set_hotkey = set_hotkey
        self.on_close = on_close
        self.paths = []
        self.bindings = {}
        self.presets = set()
        self.recording = False
        self.editing_path = None
        self.draft = None
        self.protocol('WM_DELETE_WINDOW', self.close)

        panel = ttk.Frame(self, padding=self.PADDING)
        panel.pack(fill='both', expand=True)
        panel.rowconfigure(0, weight=1)
        panel.columnconfigure(0, weight=1)
        self.table = ttk.Treeview(panel, columns=('file', 'hotkey'), show='headings', selectmode='browse', height=7)
        self.table.heading('file', text='预设音频', anchor='w')
        self.table.heading('hotkey', text='快捷键', anchor='w')
        self.table.column('file', width=340, minwidth=150)
        self.table.column('hotkey', width=190, minwidth=150, stretch=False)
        self.table.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(panel, orient='vertical', command=self.table.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.table.configure(yscrollcommand=scrollbar.set)
        self.table.bind('<<TreeviewSelect>>', self._selection_changed)
        self.table.bind('<Double-Button-1>', self._record_row)

        self.manual = ttk.Frame(panel)
        self.manual.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(10, 0))
        ttk.Label(self.manual, text='手动选择').pack(side='left', padx=(0, 6))
        self.modifiers = {name: tk.BooleanVar(self) for name in MODIFIERS}
        self.modifier_checks = []
        for name, variable in self.modifiers.items():
            check = ttk.Checkbutton(self.manual, text=name, variable=variable, command=self._manual_changed)
            check.pack(side='left', padx=(0, 4))
            self.modifier_checks.append(check)
        self.key = ttk.Combobox(self.manual, state='readonly', width=13, height=14, values=tuple(KEY_CHOICES))
        self.key.pack(side='left')
        self.key.bind('<<ComboboxSelected>>', self._manual_changed)

        editor = ttk.Frame(panel)
        editor.grid(row=2, column=0, columnspan=2, sticky='ew', pady=(8, 0))
        self.record_button = ttk.Button(editor, text='录入快捷键', width=13, command=self._toggle_recording)
        self.record_button.pack(side='left', padx=(0, 6))
        self.record_button.bind('<KeyPress>', self._capture_key)
        self.record_button.bind('<FocusOut>', lambda _event: self._cancel_recording())
        self.apply_button = ttk.Button(editor, text='应用', width=0, command=self._apply)
        self.apply_button.pack(side='left', padx=(0, 4))
        self.clear_button = ttk.Button(editor, text='清除', width=0, command=self._clear)
        self.clear_button.pack(side='left')
        ttk.Button(editor, text='完成', width=0, command=self.close).pack(side='right')
        self.feedback = tk.StringVar(self)
        ttk.Label(panel, textvariable=self.feedback, style='Muted.TLabel', wraplength=420).grid(
            row=3, column=0, columnspan=2, sticky='w', pady=(8, 0))

    def show_centered(self):
        self.update_idletasks()
        minimum_width, minimum_height = self.minsize()
        minimum_width = max(minimum_width, self.manual.winfo_reqwidth() + 2 * self.PADDING)
        self.minsize(minimum_width, minimum_height)
        width = max(minimum_width, self.winfo_reqwidth())
        height = max(minimum_height, self.winfo_reqheight())
        left = max(0, (self.winfo_screenwidth() - width) // 2)
        top = max(0, (self.winfo_screenheight() - height) // 2)
        self.geometry(f'{width}x{height}+{left}+{top}')
        self.deiconify()

    def refresh(self, presets, bindings, active, selected=None):
        selected = self._selection() if selected is None else selected
        paths = list(dict.fromkeys([*presets, *bindings]))
        rebuilt = self.paths != paths
        self.bindings = bindings
        self.presets = set(presets)
        if rebuilt:
            self.table.delete(*self.table.get_children())
            self.paths = paths
        for index, path in enumerate(self.paths):
            hotkey = bindings.get(path)
            shortcut = hotkey.label if hotkey else '—'
            if hotkey and active.get(hotkey) != path:
                shortcut += ' · 未生效'
            name = path.name if path in presets else f'{path.name}（不在预设列表）'
            if rebuilt:
                self.table.insert('', 'end', iid=str(index), values=(name, shortcut))
            else:
                self.table.item(str(index), values=(name, shortcut))
        if rebuilt and self.paths:
            row = str(self.paths.index(selected) if selected in self.paths else 0)
            self.table.selection_set(row)
            self.table.focus(row)
            self.table.see(row)
        self._load_selection()

    def _selection(self):
        rows = self.table.selection()
        return self.paths[int(rows[0])] if rows else None

    def _selection_changed(self, _event):
        if self._selection() != self.editing_path:
            self._load_selection()

    def _load_selection(self):
        self.editing_path = self._selection()
        self._stop_recording()
        self._set_draft(self.bindings.get(self.editing_path))

    def _set_draft(self, hotkey):
        self.draft = hotkey
        self.key.set(ARROW_LABELS.get(hotkey.key, hotkey.key) if hotkey else '')
        for name, variable in self.modifiers.items():
            variable.set(bool(hotkey and hotkey.modifiers & MODIFIERS[name]))
        self._show_draft()

    def _manual_changed(self, _event=None):
        key = KEY_CHOICES.get(self.key.get())
        modifiers = sum(MODIFIERS[name] for name, variable in self.modifiers.items() if variable.get())
        self.draft = Hotkey(modifiers, key) if key else None
        self._show_draft()

    def _show_draft(self):
        path = self._selection()
        available = path in self.presets
        self.record_button.configure(state='normal' if available else 'disabled')
        self.apply_button.configure(state='normal' if available and self.draft else 'disabled')
        self.clear_button.configure(state='normal' if path in self.bindings else 'disabled')
        self.key.configure(state='readonly' if available else 'disabled')
        for check in self.modifier_checks:
            check.configure(state='normal' if available else 'disabled')
        if available:
            if self.draft and self.draft != self.bindings.get(path):
                self.feedback.set(f'{self.draft.label}，点击「应用」保存。')
            else:
                self.feedback.set('双击预设可录入按键，也可以手动选择。')
        elif self.paths:
            self.feedback.set('请在列表中选择一段可用的预设音频。')
        else:
            self.feedback.set('请先添加预设音频。')

    def _toggle_recording(self):
        if self.recording:
            self._cancel_recording()
        else:
            self._start_recording()

    def _record_row(self, event):
        if self.table.identify_region(event.x, event.y) == 'cell':
            row = self.table.identify_row(event.y)
            self.table.selection_set(row)
            self.table.focus(row)
            self._selection_changed(event)
            self._start_recording()
        return 'break'

    def _start_recording(self):
        if self._selection() not in self.presets:
            return
        self.recording = True
        self.record_button.configure(text='取消录入')
        self.record_button.focus_set()
        self.apply_button.configure(state='disabled')
        self.feedback.set('现在按下单键或组合键。')

    def _stop_recording(self):
        self.recording = False
        self.record_button.configure(text='录入快捷键')

    def _cancel_recording(self):
        if self.recording:
            self._stop_recording()
            self._show_draft()

    def _capture_key(self, event):
        if not self.recording:
            return None
        if event.keycode not in MODIFIER_KEYS:
            hotkey = Hotkey.from_keypress(event)
            if hotkey is None:
                self.feedback.set('这个按键暂不支持，请换一个键。')
            else:
                self.record_hotkey(hotkey)
        return 'break'

    def record_hotkey(self, hotkey):
        self._stop_recording()
        self._set_draft(hotkey)
        self.feedback.set(f'已录入 {hotkey.label}，点击「应用」保存。')

    def _apply(self):
        self.feedback.set(self.set_hotkey(self._selection(), self.draft) or '快捷键已保存。')

    def _clear(self):
        self.feedback.set(self.set_hotkey(self._selection(), None) or '快捷键已清除。')

    def close(self):
        self.on_close()
        self.destroy()
