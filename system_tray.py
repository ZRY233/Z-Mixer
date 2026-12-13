"""Windows notification icon. Never call Tk from a native window procedure."""
from collections import deque
import ctypes as ct
from ctypes import wintypes as w


class IconData(ct.Structure):
    # NOTIFYICONDATAW V2, supported by both 32 and 64 bit Explorer.
    _fields_ = [('size', w.DWORD), ('window', w.HWND), ('identifier', w.UINT),
                ('flags', w.UINT), ('message', w.UINT), ('icon', w.HICON),
                ('tip', w.WCHAR * 128), ('state', w.DWORD), ('mask', w.DWORD),
                ('info', w.WCHAR * 256), ('timeout', w.UINT), ('title', w.WCHAR * 64),
                ('info_flags', w.DWORD)]


def _api(lib, name, result, *args):
    func = getattr(lib, name)
    func.argtypes = args
    func.restype = result
    return func


_user = ct.WinDLL('user32', use_last_error=True)
_controls = ct.WinDLL('comctl32', use_last_error=True)
_shell = ct.WinDLL('shell32', use_last_error=True)
_token = ct.c_size_t
_msg = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)
_callback = ct.WINFUNCTYPE(ct.c_ssize_t, *_msg, _token, _token)
_subclass = _api(_controls, 'SetWindowSubclass', w.BOOL, w.HWND, _callback, _token, _token)
_remove = _api(_controls, 'RemoveWindowSubclass', w.BOOL, w.HWND, _callback, _token)
_forward = _api(_controls, 'DefSubclassProc', ct.c_ssize_t, *_msg)
_notify = _api(_shell, 'Shell_NotifyIconW', w.BOOL, w.DWORD, ct.POINTER(IconData))
_load = _api(_user, 'LoadImageW', w.HANDLE, w.HINSTANCE, w.LPCWSTR, w.UINT, ct.c_int, ct.c_int, w.UINT)
_destroy = _api(_user, 'DestroyIcon', w.BOOL, w.HICON)
_create_menu = _api(_user, 'CreatePopupMenu', w.HMENU)
_append = _api(_user, 'AppendMenuW', w.BOOL, w.HMENU, w.UINT, _token, w.LPCWSTR)
_track = _api(_user, 'TrackPopupMenu', w.UINT, w.HMENU, w.UINT, ct.c_int, ct.c_int,
              ct.c_int, w.HWND, ct.c_void_p)
_destroy_menu = _api(_user, 'DestroyMenu', w.BOOL, w.HMENU)
_foreground = _api(_user, 'SetForegroundWindow', w.BOOL, w.HWND)
_cursor = _api(_user, 'GetCursorPos', w.BOOL, ct.POINTER(w.POINT))
_post = _api(_user, 'PostMessageW', w.BOOL, *_msg)
_parent = _api(_user, 'GetParent', w.HWND, w.HWND)
_register = _api(_user, 'RegisterWindowMessageW', w.UINT, w.LPCWSTR)
_TASKBAR = _register('TaskbarCreated')
_TRAY = _register('Z-Mixer.Tray.Notify')


class SystemTray:
    def __init__(self, hwnd, icon, running_icon):
        self.events = deque()
        self.window = _parent(hwnd) or hwnd
        self.callback = _callback(self._dispatch)
        self.running = False
        self.idle_icon = _load(None, str(icon), 1, 0, 0, 0x50)
        self.running_icon = _load(None, str(running_icon), 1, 0, 0, 0x50)
        self.data = IconData(ct.sizeof(IconData), self.window, 1, 7, _TRAY,
                             self.idle_icon, 'Z-Mixer · 混音已停止')
        self.attached = bool(self.data.icon and _subclass(self.window, self.callback, 2, 0))
        self.available = self.attached and bool(_notify(0, ct.byref(self.data)))

    def _dispatch(self, hwnd, message, wp, lp, _id, _data):
        if message == _TRAY:
            if lp == 0x202:  # WM_LBUTTONUP
                self.events.append('show')
            elif lp == 0x205:
                self.events.append('menu')
            return 0
        if message == _TASKBAR:
            self.events.append('restart')
        return _forward(hwnd, message, wp, lp)

    def set_running(self, running):
        self.running = running
        self.data.icon = self.running_icon if running and self.running_icon else self.idle_icon
        self.data.tip = 'Z-Mixer · 正在混音' if running else 'Z-Mixer · 混音已停止'
        if self.available:
            _notify(1, ct.byref(self.data))

    def poll(self, tray_active):
        if not self.events:
            return None
        action = self.events.popleft()
        if action == 'restart':
            self.available = bool(_notify(0, ct.byref(self.data)) or _notify(1, ct.byref(self.data)))
            return None if self.available else 'show'
        if action != 'menu':
            return action
        menu = _create_menu()
        try:
            _append(menu, 0, 1, '显示主窗口')
            _append(menu, 0, 2, '关闭混音' if self.running else '开启混音')
            _append(menu, 0x08 if tray_active else 0, 4, '托盘活跃')  # MF_CHECKED
            _append(menu, 0x800, 0, None)
            _append(menu, 0, 3, '退出 Z-Mixer')
            point = w.POINT()
            _cursor(ct.byref(point))
            _foreground(self.window)
            choice = _track(menu, 0x102, point.x, point.y, 0, self.window, None)
            _post(self.window, 0, 0, 0)
            return {1: 'show', 2: 'toggle', 3: 'exit', 4: 'toggle_active'}.get(choice)
        finally:
            _destroy_menu(menu)

    def close(self):
        if self.attached:
            _notify(2, ct.byref(self.data))
            _remove(self.window, self.callback, 2)
            self.attached = self.available = False
        self.data.icon = None
        for icon in (self.idle_icon, self.running_icon):
            if icon:
                _destroy(icon)
        self.idle_icon = self.running_icon = None
