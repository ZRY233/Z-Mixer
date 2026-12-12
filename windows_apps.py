"""Find running desktop programs that can be used as an audio capture target."""

from ctypes import POINTER, WINFUNCTYPE, Structure, WinDLL, WinError, byref, c_size_t, c_wchar, create_unicode_buffer, sizeof
from ctypes.wintypes import BOOL, DWORD, FILETIME, HANDLE, HWND, LPARAM, LONG, LPWSTR, UINT
from dataclasses import dataclass
from os import getpid


class ProcessEntry(Structure):
    _fields_ = [
        ('size', DWORD), ('usage', DWORD), ('pid', DWORD), ('heap', c_size_t), ('module', DWORD),
        ('threads', DWORD), ('parent', DWORD), ('priority', LONG), ('flags', DWORD), ('exe', c_wchar * 260),
    ]


_kernel = WinDLL('kernel32', use_last_error=True)
_user = WinDLL('user32', use_last_error=True)
_enum_callback = WINFUNCTYPE(BOOL, HWND, LPARAM)

_kernel.CreateToolhelp32Snapshot.argtypes = [DWORD, DWORD]
_kernel.CreateToolhelp32Snapshot.restype = HANDLE
for _call in (_kernel.Process32FirstW, _kernel.Process32NextW):
    _call.argtypes = [HANDLE, POINTER(ProcessEntry)]
    _call.restype = BOOL
_kernel.ProcessIdToSessionId.argtypes = [DWORD, POINTER(DWORD)]
_kernel.ProcessIdToSessionId.restype = BOOL
_kernel.OpenProcess.argtypes = [DWORD, BOOL, DWORD]
_kernel.OpenProcess.restype = HANDLE
_kernel.GetProcessTimes.argtypes = [HANDLE, POINTER(FILETIME), POINTER(FILETIME), POINTER(FILETIME), POINTER(FILETIME)]
_kernel.GetProcessTimes.restype = BOOL
_kernel.QueryFullProcessImageNameW.argtypes = [HANDLE, DWORD, LPWSTR, POINTER(DWORD)]
_kernel.QueryFullProcessImageNameW.restype = BOOL
_kernel.WaitForSingleObject.argtypes = [HANDLE, DWORD]
_kernel.WaitForSingleObject.restype = DWORD
_kernel.CloseHandle.argtypes = [HANDLE]
_kernel.CloseHandle.restype = BOOL
_user.EnumWindows.argtypes = [_enum_callback, LPARAM]
_user.EnumWindows.restype = BOOL
_user.EnumChildWindows.argtypes = [HWND, _enum_callback, LPARAM]
_user.EnumChildWindows.restype = BOOL
_user.IsWindowVisible.argtypes = [HWND]
_user.IsWindowVisible.restype = BOOL
_user.GetWindowTextLengthW.argtypes = [HWND]
_user.GetWindowTextLengthW.restype = UINT
_user.GetWindowTextW.argtypes = [HWND, LPWSTR, UINT]
_user.GetWindowTextW.restype = UINT
_user.GetWindowThreadProcessId.argtypes = [HWND, POINTER(DWORD)]
_user.GetWindowThreadProcessId.restype = DWORD

TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE = HANDLE(-1).value
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
WAIT_TIMEOUT = 258
SHELL_PROCESSES = {'explorer.exe', 'applicationframehost.exe', 'shellexperiencehost.exe', 'startmenuexperiencehost.exe'}


@dataclass(frozen=True)
class AudioApp:
    pid: int
    executable: str
    title: str
    created: int
    ancestors: tuple[int, ...] = ()
    executable_path: str = ''

    @property
    def label(self):
        title = f' · {self.title[:72]}' if self.title else ''
        return f'{self.executable} ({self.pid}){title}'


def _creation_time(handle):
    created, exited, kernel, user = (FILETIME() for _ in range(4))
    if not _kernel.GetProcessTimes(handle, byref(created), byref(exited), byref(kernel), byref(user)):
        raise WinError()
    return (created.dwHighDateTime << 32) | created.dwLowDateTime


class AudioTarget:
    def __init__(self, app):
        self.app = app
        self.handle = _kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, app.pid)
        if not self.handle:
            raise WinError()
        try:
            if _creation_time(self.handle) != app.created or not self.alive:
                raise OSError('该软件已退出或重启，请重新选择。')
        except OSError:
            self.close()
            raise

    @property
    def alive(self):
        return self.handle is not None and _kernel.WaitForSingleObject(self.handle, 0) == WAIT_TIMEOUT

    def close(self):
        if self.handle is not None:
            _kernel.CloseHandle(self.handle)
            self.handle = None


def _process_snapshot():
    snapshot = _kernel.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE:
        raise WinError()
    try:
        entry = ProcessEntry(size=sizeof(ProcessEntry))
        processes = {}
        found = _kernel.Process32FirstW(snapshot, byref(entry))
        while found:
            processes[entry.pid] = (entry.exe, entry.parent)
            found = _kernel.Process32NextW(snapshot, byref(entry))
        return processes
    finally:
        _kernel.CloseHandle(snapshot)


def _window_titles(processes):
    titles = {}

    def owner(window):
        pid = DWORD()
        _user.GetWindowThreadProcessId(window, byref(pid))
        return pid.value

    @_enum_callback
    def visit(window, _data):
        if not _user.IsWindowVisible(window):
            return True
        length = _user.GetWindowTextLengthW(window)
        if not length:
            return True
        title = create_unicode_buffer(length + 1)
        _user.GetWindowTextW(window, title, len(title))
        pid = owner(window)
        if processes.get(pid, ('', 0))[0].casefold() == 'applicationframehost.exe':
            frame_pid = pid

            @_enum_callback
            def find_content(child, _context):
                nonlocal pid
                child_pid = owner(child)
                if child_pid in processes and child_pid != frame_pid and _user.IsWindowVisible(child):
                    pid = child_pid
                    return False
                return True

            _user.EnumChildWindows(window, find_content, 0)
        if title.value:
            titles.setdefault(pid, title.value)
        return True

    _user.EnumWindows(visit, 0)
    return titles


def _ancestors(pid, processes):
    seen = {pid}
    parents = []
    while pid in processes:
        pid = processes[pid][1]
        if pid in seen or pid not in processes:
            break
        parents.append(pid)
        seen.add(pid)
    return tuple(parents)


def processes_with_ancestors(pids):
    processes = _process_snapshot()
    return pids | {parent for pid in pids for parent in _ancestors(pid, processes)}


def running_audio_apps():
    processes = _process_snapshot()
    names = {pid: name.casefold() for pid, (name, _) in processes.items()}
    windows = _window_titles(processes)
    session = DWORD()
    if not _kernel.ProcessIdToSessionId(getpid(), byref(session)):
        raise WinError()
    our_tree = {getpid(), *_ancestors(getpid(), processes)}

    def app_root(pid):
        root = pid
        visited = set()
        while pid not in visited:
            visited.add(pid)
            parent = processes[pid][1]
            if names.get(parent) != names[pid]:
                break
            if parent in windows:
                root = parent
            pid = parent
        return root

    titles = {}
    for pid, title in windows.items():
        if pid in processes:
            titles.setdefault(app_root(pid), title)

    apps = []
    other_session = DWORD()
    image_path = create_unicode_buffer(32768)
    for pid in {app_root(pid) for pid in processes} - our_tree:
        if names[pid] in SHELL_PROCESSES:
            continue
        if not _kernel.ProcessIdToSessionId(pid, byref(other_session)) or other_session.value != session.value:
            continue
        handle = _kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            continue
        try:
            created = _creation_time(handle)
            path_size = DWORD(len(image_path))
            path = image_path.value if _kernel.QueryFullProcessImageNameW(handle, 0, image_path, byref(path_size)) else ''
        except OSError:
            continue
        finally:
            _kernel.CloseHandle(handle)
        apps.append(AudioApp(pid, processes[pid][0], titles.get(pid, ''), created, _ancestors(pid, processes), path))
    return sorted(apps, key=lambda app: (not app.title, app.executable.casefold(), app.pid))
