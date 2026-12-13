"""Capture a selected Windows process tree, or playback outside this application."""

from ctypes import (
    HRESULT, POINTER, OleDLL, Structure, WinDLL, WinError, addressof, byref,
    c_int, c_int16, c_int64, c_uint64, c_void_p, sizeof,
)
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, WORD
from os import getpid
from threading import Event, Thread
from time import monotonic

from comtypes import COMMETHOD, COMObject, GUID, IUnknown, CoInitializeEx, CoUninitialize
import numpy as np


class WaveFormat(Structure):
    _layout_ = 'ms'
    _pack_ = 1
    _fields_ = [('tag', WORD), ('channels', WORD), ('rate', DWORD), ('bytes_per_second', DWORD),
                ('block_size', WORD), ('bits', WORD), ('extra_size', WORD)]


class ProcessLoopbackParams(Structure):
    _fields_ = [('activation_type', c_int), ('process_id', DWORD), ('loopback_mode', c_int)]


class Blob(Structure):
    _fields_ = [('size', DWORD), ('address', c_void_p)]


class BlobVariant(Structure):
    _fields_ = [('kind', WORD), ('reserved', WORD * 3), ('blob', Blob)]


class IAudioCaptureClient(IUnknown):
    _iid_ = GUID('{C8ADBD64-E71E-48a0-A4DE-185C395CD317}')
    _methods_ = [
        COMMETHOD([], HRESULT, 'GetBuffer', (['out'], POINTER(c_void_p), 'data'),
                  (['out'], POINTER(DWORD), 'frames'), (['out'], POINTER(DWORD), 'flags'),
                  (['in'], POINTER(c_uint64), 'device_position'), (['in'], POINTER(c_uint64), 'timestamp')),
        COMMETHOD([], HRESULT, 'ReleaseBuffer', (['in'], DWORD, 'frames')),
        COMMETHOD([], HRESULT, 'GetNextPacketSize', (['out'], POINTER(DWORD), 'frames')),
    ]


class IAudioClient(IUnknown):
    _iid_ = GUID('{1CB9AD4C-DBFA-4c32-B178-C2F568A703B2}')
    _methods_ = [
        COMMETHOD([], HRESULT, 'Initialize', (['in'], c_int, 'mode'), (['in'], DWORD, 'flags'),
                  (['in'], c_int64, 'buffer_duration'), (['in'], c_int64, 'periodicity'),
                  (['in'], POINTER(WaveFormat), 'format'), (['in'], POINTER(GUID), 'session')),
        COMMETHOD([], HRESULT, 'GetBufferSize', (['out'], POINTER(DWORD), 'frames')),
        COMMETHOD([], HRESULT, 'GetStreamLatency', (['out'], POINTER(c_int64), 'latency')),
        COMMETHOD([], HRESULT, 'GetCurrentPadding', (['out'], POINTER(DWORD), 'frames')),
        COMMETHOD([], HRESULT, 'IsFormatSupported', (['in'], c_int, 'mode'),
                  (['in'], POINTER(WaveFormat), 'format'), (['out'], POINTER(POINTER(WaveFormat)), 'closest')),
        COMMETHOD([], HRESULT, 'GetMixFormat', (['out'], POINTER(POINTER(WaveFormat)), 'format')),
        COMMETHOD([], HRESULT, 'GetDevicePeriod', (['out'], POINTER(c_int64), 'default_period'),
                  (['out'], POINTER(c_int64), 'minimum_period')),
        COMMETHOD([], HRESULT, 'Start'),
        COMMETHOD([], HRESULT, 'Stop'),
        COMMETHOD([], HRESULT, 'Reset'),
        COMMETHOD([], HRESULT, 'SetEventHandle', (['in'], HANDLE, 'event')),
        COMMETHOD([], HRESULT, 'GetService', (['in'], POINTER(GUID), 'iid'),
                  (['out'], POINTER(POINTER(IAudioCaptureClient)), 'service')),
    ]


class IActivationOperation(IUnknown):
    _iid_ = GUID('{72A22D78-CDE4-431d-B8CC-843A71199B6D}')
    _methods_ = [COMMETHOD([], HRESULT, 'GetActivateResult', (['out'], POINTER(HRESULT), 'result'),
                           (['out'], POINTER(POINTER(IUnknown)), 'interface'))]


class IActivationHandler(IUnknown):
    _iid_ = GUID('{41D949AB-9862-444a-80F6-C261334DA5EB}')
    _methods_ = [COMMETHOD([], HRESULT, 'ActivateCompleted', (['in'], POINTER(IActivationOperation), 'operation'))]


class IAgileObject(IUnknown):
    _iid_ = GUID('{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}')
    _methods_ = []


class ActivationHandler(COMObject):
    _com_interfaces_ = [IActivationHandler, IAgileObject]

    def __init__(self, process_id):
        super().__init__()
        self.completed = Event()
        self.error = None
        self.client = None
        mode = 1 if process_id is None else 0  # Exclude this tree or include the selected tree.
        self.params = ProcessLoopbackParams(1, process_id if process_id is not None else getpid(), mode)
        self.variant = BlobVariant(65, (WORD * 3)(), Blob(sizeof(self.params), addressof(self.params)))

    def ActivateCompleted(self, operation):
        try:
            result, interface = operation.GetActivateResult()
            if result < 0:
                raise OSError(f'WASAPI 激活失败 (0x{result & 0xffffffff:08X})')
            self.client = interface.QueryInterface(IAudioClient)
        except Exception as error:
            self.error = error
        finally:
            self.completed.set()
        return 0


_activate = OleDLL('mmdevapi').ActivateAudioInterfaceAsync
_activate.argtypes = [LPCWSTR, POINTER(GUID), POINTER(BlobVariant), POINTER(IActivationHandler),
                      POINTER(POINTER(IActivationOperation))]
_activate.restype = HRESULT

_kernel = WinDLL('kernel32', use_last_error=True)
_kernel.CreateEventW.argtypes = [c_void_p, BOOL, BOOL, LPCWSTR]
_kernel.CreateEventW.restype = HANDLE
_kernel.WaitForSingleObject.argtypes = [HANDLE, DWORD]
_kernel.WaitForSingleObject.restype = DWORD
_kernel.CloseHandle.argtypes = [HANDLE]
_kernel.CloseHandle.restype = BOOL

WAIT_OBJECT_0, WAIT_TIMEOUT = 0, 258
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2


class SystemAudioCapture:
    def __init__(self, sample_rate, receive, process_id=None):
        self.sample_rate = sample_rate
        self.receive = receive
        self.process_id = process_id
        self.ready = Event()
        self.error = None
        self._stop = Event()
        self._samples = np.empty((2048, 2), dtype=np.float32)
        self._thread = Thread(target=self._run, name='Windows playback capture', daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    def wait_stopped(self, timeout=0):
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _audio_client(self):
        handler = ActivationHandler(self.process_id)
        operation = POINTER(IActivationOperation)()
        _activate(r'VAD\Process_Loopback', byref(IAudioClient._iid_), byref(handler.variant),
                  handler.QueryInterface(IActivationHandler), byref(operation))
        deadline = monotonic() + 5
        while not handler.completed.wait(0.05):
            if self._stop.is_set():
                return None
            if monotonic() >= deadline:
                raise TimeoutError('Windows 系统音频捕获启动超时。')
        if handler.error is not None:
            raise handler.error
        return handler.client

    def _run(self):
        try:
            CoInitializeEx(0)  # COINIT_MULTITHREADED
            try:
                self._capture()
            finally:
                CoUninitialize()
        except Exception as error:
            self.error = str(error)

    def _capture(self):
        client = self._audio_client()
        if client is None or self._stop.is_set():
            return
        rate = self.sample_rate
        format = WaveFormat(1, 2, rate, rate * 4, 4, 16, 0)
        flags = AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
        client.Initialize(0, flags, 0, 0, byref(format), None)
        capture = client.GetService(byref(IAudioCaptureClient._iid_))
        event = _kernel.CreateEventW(None, False, False, None)
        if not event:
            raise WinError()
        try:
            client.SetEventHandle(event)
            client.Start()
            self.ready.set()
            try:
                while not self._stop.is_set():
                    result = _kernel.WaitForSingleObject(event, 50)
                    if result == WAIT_TIMEOUT:
                        continue
                    if result != WAIT_OBJECT_0:
                        raise WinError()
                    self._read_packets(capture)
            finally:
                client.Stop()
        finally:
            _kernel.CloseHandle(event)

    def _read_packets(self, capture):
        while not self._stop.is_set() and capture.GetNextPacketSize():
            address, frames, flags = capture.GetBuffer(None, None)
            try:
                if frames > len(self._samples):
                    self._samples = np.empty((frames, 2), dtype=np.float32)
                samples = self._samples[:frames]
                if flags & AUDCLNT_BUFFERFLAGS_SILENT:
                    samples.fill(0)
                else:
                    # The PCM pointer expires at ReleaseBuffer. Convert into owned storage first.
                    pcm = (c_int16 * (frames * 2)).from_address(address)
                    np.multiply(np.frombuffer(pcm, dtype='<i2').reshape(-1, 2), 1 / 32768,
                                out=samples, dtype=np.float32)
            finally:
                capture.ReleaseBuffer(frames)
            self.receive(samples)  # AudioBuffer.write copies synchronously.
