"""Recycle one Windows file, vetoing any permanent deletion by the shell."""

from ctypes import HRESULT, POINTER, WinDLL, byref, c_void_p
from ctypes.wintypes import BOOL, DWORD, HWND, LPCWSTR

from comtypes import COMError, COMObject, CoCreateInstance, GUID, IUnknown, STDMETHOD, hresult


CLSID_FILE_OPERATION = GUID('{3AD05575-8857-4850-9277-11B85BDB8E09}')
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_NOERRORUI = 0x0400
FOFX_RECYCLEONDELETE = 0x00080000
FOFX_EARLYFAILURE = 0x00100000
FOFX_ADDUNDORECORD = 0x20000000
TSF_DELETE_RECYCLE_IF_POSSIBLE = 0x80


class IShellItem(IUnknown):
    _iid_ = GUID('{43826D1E-E718-42EE-BC55-A1E261C37BFE}')
    _methods_ = []


class IFileOperationProgressSink(IUnknown):
    _iid_ = GUID('{04B0F1A7-9490-44BC-96E1-4296A31252E2}')
    _methods_ = [
        STDMETHOD(HRESULT, 'StartOperations'),
        STDMETHOD(HRESULT, 'FinishOperations', [HRESULT]),
        STDMETHOD(HRESULT, 'PreRenameItem', [DWORD, c_void_p, LPCWSTR]),
        STDMETHOD(HRESULT, 'PostRenameItem', [DWORD, c_void_p, LPCWSTR, HRESULT, c_void_p]),
        STDMETHOD(HRESULT, 'PreMoveItem', [DWORD, c_void_p, c_void_p, LPCWSTR]),
        STDMETHOD(HRESULT, 'PostMoveItem', [DWORD, c_void_p, c_void_p, LPCWSTR, HRESULT, c_void_p]),
        STDMETHOD(HRESULT, 'PreCopyItem', [DWORD, c_void_p, c_void_p, LPCWSTR]),
        STDMETHOD(HRESULT, 'PostCopyItem', [DWORD, c_void_p, c_void_p, LPCWSTR, HRESULT, c_void_p]),
        STDMETHOD(HRESULT, 'PreDeleteItem', [DWORD, c_void_p]),
        STDMETHOD(HRESULT, 'PostDeleteItem', [DWORD, c_void_p, HRESULT, c_void_p]),
        STDMETHOD(HRESULT, 'PreNewItem', [DWORD, c_void_p, LPCWSTR]),
        STDMETHOD(HRESULT, 'PostNewItem', [DWORD, c_void_p, LPCWSTR, LPCWSTR, DWORD, HRESULT, c_void_p]),
        STDMETHOD(HRESULT, 'UpdateProgress', [DWORD, DWORD]),
        STDMETHOD(HRESULT, 'ResetTimer'),
        STDMETHOD(HRESULT, 'PauseTimer'),
        STDMETHOD(HRESULT, 'ResumeTimer'),
    ]


class RecycleOnly(COMObject):
    _com_interfaces_ = [IFileOperationProgressSink]

    def PreDeleteItem(self, this, flags, item):
        # Return the veto HRESULT directly, before Windows touches the file.
        return hresult.S_OK if flags & TSF_DELETE_RECYCLE_IF_POSSIBLE else hresult.E_FAIL

    def PostDeleteItem(self, this, flags, item, result, recycled):
        return hresult.S_OK


class IFileOperation(IUnknown):
    _iid_ = GUID('{947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8}')
    _methods_ = [
        STDMETHOD(HRESULT, 'Advise', [c_void_p, POINTER(DWORD)]),
        STDMETHOD(HRESULT, 'Unadvise', [DWORD]),
        STDMETHOD(HRESULT, 'SetOperationFlags', [DWORD]),
        STDMETHOD(HRESULT, 'SetProgressMessage', [LPCWSTR]),
        STDMETHOD(HRESULT, 'SetProgressDialog', [c_void_p]),
        STDMETHOD(HRESULT, 'SetProperties', [c_void_p]),
        STDMETHOD(HRESULT, 'SetOwnerWindow', [HWND]),
        STDMETHOD(HRESULT, 'ApplyPropertiesToItem', [c_void_p]),
        STDMETHOD(HRESULT, 'ApplyPropertiesToItems', [c_void_p]),
        STDMETHOD(HRESULT, 'RenameItem', [c_void_p, LPCWSTR, c_void_p]),
        STDMETHOD(HRESULT, 'RenameItems', [c_void_p, LPCWSTR]),
        STDMETHOD(HRESULT, 'MoveItem', [c_void_p, c_void_p, LPCWSTR, c_void_p]),
        STDMETHOD(HRESULT, 'MoveItems', [c_void_p, c_void_p]),
        STDMETHOD(HRESULT, 'CopyItem', [c_void_p, c_void_p, LPCWSTR, c_void_p]),
        STDMETHOD(HRESULT, 'CopyItems', [c_void_p, c_void_p]),
        STDMETHOD(HRESULT, 'DeleteItem', [POINTER(IShellItem), POINTER(IFileOperationProgressSink)]),
        STDMETHOD(HRESULT, 'DeleteItems', [c_void_p]),
        STDMETHOD(HRESULT, 'NewItem', [c_void_p, DWORD, LPCWSTR, LPCWSTR, c_void_p]),
        STDMETHOD(HRESULT, 'PerformOperations'),
        STDMETHOD(HRESULT, 'GetAnyOperationsAborted', [POINTER(BOOL)]),
    ]


_shell_item = WinDLL('shell32').SHCreateItemFromParsingName
_shell_item.argtypes = [LPCWSTR, c_void_p, POINTER(GUID), POINTER(POINTER(IShellItem))]
_shell_item.restype = HRESULT


def recycle_file(path):
    if not path.is_file():
        raise OSError(f'找不到音频文件：{path}')
    item = POINTER(IShellItem)()
    _shell_item(str(path.absolute()), None, byref(IShellItem._iid_), byref(item))
    try:
        operation = CoCreateInstance(CLSID_FILE_OPERATION, IFileOperation)
        operation.SetOperationFlags(FOFX_RECYCLEONDELETE | FOFX_ADDUNDORECORD | FOF_SILENT
                                    | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOFX_EARLYFAILURE)
        operation.DeleteItem(item, RecycleOnly().QueryInterface(IFileOperationProgressSink))
        operation.PerformOperations()
        aborted = BOOL()
        operation.GetAnyOperationsAborted(byref(aborted))
    except COMError as error:
        raise OSError(error.text) from error
    if aborted.value or path.exists():
        raise OSError('Windows 未能将文件移到回收站。')
