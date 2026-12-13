"""Non-blocking Windows directory notifications for the local preset list."""
from ctypes import WinDLL, c_void_p
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR
from time import monotonic


_kernel = WinDLL('kernel32', use_last_error=True)
_kernel.FindFirstChangeNotificationW.argtypes = [LPCWSTR, BOOL, DWORD]
_kernel.FindFirstChangeNotificationW.restype = HANDLE
_kernel.FindNextChangeNotification.argtypes = [HANDLE]
_kernel.FindNextChangeNotification.restype = BOOL
_kernel.FindCloseChangeNotification.argtypes = [HANDLE]
_kernel.FindCloseChangeNotification.restype = BOOL
_kernel.WaitForSingleObject.argtypes = [HANDLE, DWORD]
_kernel.WaitForSingleObject.restype = DWORD
INVALID_HANDLE = c_void_p(-1).value
FILE_NOTIFY_CHANGE_FILE_NAME = 1
FILE_NOTIFY_CHANGE_DIR_NAME = 2
WAIT_TIMEOUT = 258


def _watch(path, changes):
    handle = _kernel.FindFirstChangeNotificationW(str(path), False, changes)
    return None if handle == INVALID_HANDLE else handle


class DirectoryWatcher:
    def __init__(self, directory):
        self.directory = directory
        self._open(monotonic())

    def _open(self, now):
        # A watch on a renamed folder stays attached to the old directory object.
        self.parent = _watch(self.directory.parent, FILE_NOTIFY_CHANGE_DIR_NAME)
        self.handle = _watch(self.directory, FILE_NOTIFY_CHANGE_FILE_NAME)
        self.next_check = now + (30 if self.handle else 1)

    def changed(self, now):
        if now >= self.next_check or (self.parent and _kernel.WaitForSingleObject(self.parent, 0) != WAIT_TIMEOUT):
            self.close()
            self._open(now)
            return True
        if not self.handle:
            return False
        result = _kernel.WaitForSingleObject(self.handle, 0)
        if result == WAIT_TIMEOUT:
            return False
        # Rearm before the scan so changes arriving during enumeration are not lost.
        if result != 0 or not _kernel.FindNextChangeNotification(self.handle):
            self.close()
            self.next_check = now + 1
        return True

    def close(self):
        if self.parent:
            _kernel.FindCloseChangeNotification(self.parent)
            self.parent = None
        if self.handle:
            _kernel.FindCloseChangeNotification(self.handle)
            self.handle = None
