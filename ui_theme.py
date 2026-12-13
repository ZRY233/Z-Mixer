import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from tkinter import ttk
import winreg


THEME_LABELS = {'light': '浅色', 'dark': '深色', 'system': '跟随系统'}
FONT = 'Microsoft YaHei UI'


@dataclass(frozen=True)
class Palette:
    background: str
    panel: str
    control: str
    hover: str
    border: str
    text: str
    muted: str
    accent: str
    accent_hover: str
    accent_text: str
    selection: str
    selection_hover: str
    progress: str
    selected_progress: str
    live: str
    warning: str


LIGHT = Palette(
    background='#edf3f9', panel='#ffffff', control='#f2f6fb', hover='#e5eef9', border='#c7d5e6',
    text='#17273f', muted='#4d6079', accent='#2458c4', accent_hover='#1946a4', accent_text='#ffffff',
    selection='#d9e7ff', selection_hover='#c3d9f8', progress='#d2e5fa', selected_progress='#b5d3f5',
    live='#156846', warning='#a44024',
)
DARK = Palette(
    background='#141d2a', panel='#1c2838', control='#263649', hover='#30465f', border='#40546d',
    text='#edf4ff', muted='#afc2da', accent='#83aeff', accent_hover='#a1c3ff', accent_text='#102039',
    selection='#324f76', selection_hover='#3a5a84', progress='#2b4563', selected_progress='#436991',
    live='#79dbac', warning='#ffae92',
)


def system_prefers_dark():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:
            return winreg.QueryValueEx(key, 'AppsUseLightTheme')[0] == 0
    except OSError:
        return False


def setup_styles(root, dark):
    colors = DARK if dark else LIGHT
    root.configure(background=colors.background)
    style = ttk.Style(root)
    style.theme_use('clam')
    style.configure('.', font=(FONT, 10), background=colors.panel, foreground=colors.text,
                    bordercolor=colors.border, lightcolor=colors.border, darkcolor=colors.border,
                    troughcolor=colors.control, arrowcolor=colors.text)
    style.configure('TFrame', background=colors.panel)
    style.configure('Card.TFrame', borderwidth=1, relief='solid')
    style.configure('MonitorSources.TFrame', background=colors.control, borderwidth=1, relief='solid')
    style.configure('Page.TFrame', background=colors.background)
    style.configure('TLabel', background=colors.panel, foreground=colors.text)
    style.configure('TEntry', fieldbackground=colors.control, foreground=colors.text,
                    insertcolor=colors.text, padding=6, selectbackground=colors.selection,
                    selectforeground=colors.text)
    style.configure('Page.TLabel', background=colors.background, foreground=colors.muted)
    style.configure('Title.TButton', background=colors.background, foreground=colors.text, font=(FONT, 23, 'bold'),
                    borderwidth=0, relief='flat', padding=0, anchor='w', focuscolor=colors.accent)
    style.map('Title.TButton', background=[('active', colors.background)],
              foreground=[('active', colors.accent), ('focus', colors.accent)])
    style.configure('Section.TLabel', font=(FONT, 12, 'bold'))
    style.configure('Muted.TLabel', foreground=colors.muted)
    style.configure('Live.TLabel', background=colors.background, foreground=colors.live)
    style.configure('AudioActivity.TLabel', foreground=colors.live)
    style.configure('Warning.TLabel', background=colors.background, foreground=colors.warning)
    style.configure('TButton', background=colors.control, padding=(13, 7), focuscolor=colors.accent)
    style.map('TButton', background=[('active', colors.hover)], foreground=[('disabled', colors.muted)])
    style.configure('AudioSource.TButton', padding=(7, 5), anchor='w')
    style.configure('Theme.TButton', padding=(7, 2))
    style.configure('Accent.TButton', background=colors.accent, foreground=colors.accent_text, font=(FONT, 10, 'bold'),
                    lightcolor=colors.accent, darkcolor=colors.accent, bordercolor=colors.accent,
                    focuscolor=colors.accent_text)
    style.map('Accent.TButton', background=[('active', colors.accent_hover), ('pressed', colors.accent_hover)])
    danger = '#cf303b' if dark else '#c62834'
    style.configure('Danger.TButton', background=danger, foreground='#ffffff', font=(FONT, 10, 'bold'),
                    lightcolor=danger, darkcolor=danger, bordercolor=danger, focuscolor='#ffffff')
    style.map('Danger.TButton', background=[('pressed', '#8c1520'), ('active', '#ad1f2a')])
    style.configure('TCombobox', background=colors.control, fieldbackground=colors.control, arrowcolor=colors.text,
                    padding=6, selectbackground=colors.control, selectforeground=colors.text)
    style.map('TCombobox', background=[('active', colors.hover)],
              fieldbackground=[('readonly', colors.control), ('disabled', colors.panel)],
              foreground=[('disabled', colors.muted), ('readonly', colors.text)],
              arrowcolor=[('disabled', colors.muted)])
    style.configure('TCheckbutton', indicatorbackground=colors.control, indicatorforeground=colors.accent,
                    focuscolor=colors.accent, padding=2)
    style.map('TCheckbutton', background=[('active', colors.panel)],
              indicatorbackground=[('selected', colors.selection), ('active', colors.hover)])
    style.configure('MonitorSources.TCheckbutton', background=colors.control, indicatorbackground=colors.panel)
    style.map('MonitorSources.TCheckbutton', background=[('active', colors.control)])
    style.configure('Horizontal.TScale', background=colors.accent, troughcolor=colors.control, sliderlength=14)
    style.map('Horizontal.TScale', background=[('active', colors.accent_hover)])
    style.configure('Horizontal.TProgressbar', background=colors.accent, troughcolor=colors.control, borderwidth=0,
                    lightcolor=colors.accent, darkcolor=colors.accent, thickness=6)
    style.configure('Treeview', background=colors.panel, fieldbackground=colors.panel, rowheight=30)
    style.configure('Treeview.Heading', background=colors.control, font=(FONT, 9, 'bold'), padding=(8, 5))
    style.map('Treeview', background=[('selected', colors.selection)], foreground=[('selected', colors.text)])
    style.map('Treeview.Heading', background=[('active', colors.hover), ('pressed', colors.hover)])
    style.map('PresetRow', background=[('selected', 'active', colors.selection_hover), ('active', colors.hover)])
    style.configure('PresetProgress', background=colors.progress)
    style.map('PresetProgress', background=[('selected', colors.selected_progress)])
    style.map('TScrollbar', background=[('active', colors.hover), ('pressed', colors.border)])
    _style_combobox_lists(root, colors)


def _style_combobox_lists(root, colors):
    list_options = {
        'background': colors.control, 'foreground': colors.text,
        'selectBackground': colors.selection, 'selectForeground': colors.text,
    }
    for option, value in list_options.items():
        root.option_add(f'*TCombobox*Listbox.{option}', value)
    root.option_add('*TCombobox*Listbox.font', (FONT, 10))

    # Tk creates each combobox listbox once. Recolor ones already opened.
    widgets = [str(root)]
    while widgets:
        widget = widgets.pop()
        widgets.extend(root.tk.splitlist(root.tk.call('winfo', 'children', widget)))
        if widget.endswith('.popdown.f.l'):
            for option, value in list_options.items():
                root.tk.call(widget, 'configure', f'-{option.lower()}', value)


_get_ancestor = ctypes.windll.user32.GetAncestor
_get_ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
_get_ancestor.restype = wintypes.HWND
_set_window_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
_set_window_attribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
_set_window_attribute.restype = ctypes.c_long


def _colorref(color):
    return int.from_bytes(bytes.fromhex(color[1:]), 'little')


def set_title_bar_mode(window, dark):
    if window.overrideredirect():
        return
    hwnd = _get_ancestor(window.winfo_id(), 2)  # GA_ROOT retrieves Tk's native outer window.
    for attribute, value in (
        (20, wintypes.BOOL(dark)),  # DWMWA_USE_IMMERSIVE_DARK_MODE
        (35, wintypes.DWORD(_colorref(DARK.background) if dark else 0xffffffff)),  # DWMWA_CAPTION_COLOR
        (36, wintypes.DWORD(_colorref(DARK.text) if dark else 0xffffffff)),  # DWMWA_TEXT_COLOR
    ):
        _set_window_attribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))
