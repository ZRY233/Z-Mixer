"""Read Windows playback-session meters while an audio source popup is displayed."""

from ctypes import HRESULT, Structure, POINTER, c_float, c_int, c_void_p
from ctypes.wintypes import DWORD, LPCWSTR, LPWSTR, UINT
from os import getpid
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic

from comtypes import COMMETHOD, COMError, CoCreateInstance, CoInitializeEx, CoUninitialize, GUID, IUnknown

from windows_apps import processes_with_ancestors


class IMMDevice(IUnknown):
    _iid_ = GUID('{D666063F-1587-4E43-81F1-B948E807363F}')
    _methods_ = [COMMETHOD([], HRESULT, 'Activate', (['in'], POINTER(GUID), 'iid'),
                           (['in'], DWORD, 'context'), (['in'], c_void_p, 'parameters'),
                           (['out'], POINTER(POINTER(IUnknown)), 'interface'))]


class IMMDeviceCollection(IUnknown):
    _iid_ = GUID('{0BD7A1BE-7A1A-44DB-8397-C0E9E6D12C39}')
    _methods_ = [
        COMMETHOD([], HRESULT, 'GetCount', (['out'], POINTER(UINT), 'count')),
        COMMETHOD([], HRESULT, 'Item', (['in'], UINT, 'index'), (['out'], POINTER(POINTER(IMMDevice)), 'device')),
    ]


class PropertyKey(Structure):
    _fields_ = [('fmtid', GUID), ('pid', DWORD)]


class IMMNotificationClient(IUnknown):
    _iid_ = GUID('{7991EEC9-7E89-4D85-8390-6C703CEC60C0}')
    _methods_ = [
        COMMETHOD([], HRESULT, 'OnDeviceStateChanged', (['in'], LPCWSTR, 'device'), (['in'], DWORD, 'state')),
        COMMETHOD([], HRESULT, 'OnDeviceAdded', (['in'], LPCWSTR, 'device')),
        COMMETHOD([], HRESULT, 'OnDeviceRemoved', (['in'], LPCWSTR, 'device')),
        COMMETHOD([], HRESULT, 'OnDefaultDeviceChanged', (['in'], c_int, 'flow'), (['in'], c_int, 'role'),
                  (['in'], LPCWSTR, 'device')),
        COMMETHOD([], HRESULT, 'OnPropertyValueChanged', (['in'], LPCWSTR, 'device'),
                  (['in'], PropertyKey, 'key')),
    ]


class IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID('{A95664D2-9614-4F35-A746-DE8DB63617E6}')
    _methods_ = [COMMETHOD([], HRESULT, 'EnumAudioEndpoints', (['in'], c_int, 'flow'),
                           (['in'], DWORD, 'state'), (['out'], POINTER(POINTER(IMMDeviceCollection)), 'devices')),
                 COMMETHOD([], HRESULT, 'GetDefaultAudioEndpoint', (['in'], c_int, 'flow'), (['in'], c_int, 'role'),
                           (['out'], POINTER(POINTER(IMMDevice)), 'device')),
                 COMMETHOD([], HRESULT, 'GetDevice', (['in'], LPCWSTR, 'id'),
                           (['out'], POINTER(POINTER(IMMDevice)), 'device')),
                 COMMETHOD([], HRESULT, 'RegisterEndpointNotificationCallback',
                           (['in'], POINTER(IMMNotificationClient), 'client')),
                 COMMETHOD([], HRESULT, 'UnregisterEndpointNotificationCallback',
                           (['in'], POINTER(IMMNotificationClient), 'client'))]


class IAudioSessionControl(IUnknown):
    _iid_ = GUID('{F4B1A599-7266-4319-A8CA-E70ACB11E8CD}')
    _methods_ = [
        COMMETHOD([], HRESULT, 'GetState', (['out'], POINTER(c_int), 'state')),
        COMMETHOD([], HRESULT, 'GetDisplayName', (['out'], POINTER(LPWSTR), 'name')),
        COMMETHOD([], HRESULT, 'SetDisplayName', (['in'], LPCWSTR, 'name'), (['in'], POINTER(GUID), 'context')),
        COMMETHOD([], HRESULT, 'GetIconPath', (['out'], POINTER(LPWSTR), 'path')),
        COMMETHOD([], HRESULT, 'SetIconPath', (['in'], LPCWSTR, 'path'), (['in'], POINTER(GUID), 'context')),
        COMMETHOD([], HRESULT, 'GetGroupingParam', (['out'], POINTER(GUID), 'group')),
        COMMETHOD([], HRESULT, 'SetGroupingParam', (['in'], POINTER(GUID), 'group'),
                  (['in'], POINTER(GUID), 'context')),
        COMMETHOD([], HRESULT, 'RegisterAudioSessionNotification', (['in'], POINTER(IUnknown), 'events')),
        COMMETHOD([], HRESULT, 'UnregisterAudioSessionNotification', (['in'], POINTER(IUnknown), 'events')),
    ]


class IAudioSessionControl2(IAudioSessionControl):
    _iid_ = GUID('{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}')
    _methods_ = [
        COMMETHOD([], HRESULT, 'GetSessionIdentifier', (['out'], POINTER(LPWSTR), 'identifier')),
        COMMETHOD([], HRESULT, 'GetSessionInstanceIdentifier', (['out'], POINTER(LPWSTR), 'identifier')),
        COMMETHOD([], HRESULT, 'GetProcessId', (['out'], POINTER(DWORD), 'pid')),
    ]


class IAudioSessionEnumerator(IUnknown):
    _iid_ = GUID('{E2F5BB11-0570-40CA-ACDD-3AA01277DEE8}')
    _methods_ = [
        COMMETHOD([], HRESULT, 'GetCount', (['out'], POINTER(c_int), 'count')),
        COMMETHOD([], HRESULT, 'GetSession', (['in'], c_int, 'index'),
                  (['out'], POINTER(POINTER(IAudioSessionControl)), 'session')),
    ]


class IAudioSessionManager2(IUnknown):
    _iid_ = GUID('{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}')
    _methods_ = [
        COMMETHOD([], HRESULT, 'GetAudioSessionControl', (['in'], POINTER(GUID), 'session_id'),
                  (['in'], DWORD, 'flags'), (['out'], POINTER(POINTER(IAudioSessionControl)), 'session')),
        COMMETHOD([], HRESULT, 'GetSimpleAudioVolume', (['in'], POINTER(GUID), 'session_id'),
                  (['in'], DWORD, 'flags'), (['out'], POINTER(POINTER(IUnknown)), 'volume')),
        COMMETHOD([], HRESULT, 'GetSessionEnumerator', (['out'], POINTER(POINTER(IAudioSessionEnumerator)), 'sessions')),
    ]


class IAudioMeterInformation(IUnknown):
    _iid_ = GUID('{C02216F6-8C67-4B5B-9D00-D008E73E0064}')
    _methods_ = [COMMETHOD([], HRESULT, 'GetPeakValue', (['out'], POINTER(c_float), 'peak'))]


DEVICE_ENUMERATOR = GUID('{BCDE0395-E52F-467C-8E3D-C4579291692E}')
LIVE_DOT = '●'
POLL_SECONDS = 0.20
DOT_HOLD_SECONDS = 0.45
SESSION_REFRESH_SECONDS = 0.65
DEVICE_REFRESH_SECONDS = 3.0


def _session_managers(enumerator, stopped):
    endpoints = enumerator.EnumAudioEndpoints(0, 1)  # eRender, DEVICE_STATE_ACTIVE
    managers = []
    for index in range(endpoints.GetCount()):
        if stopped.is_set():
            break
        try:
            device = endpoints.Item(index)
            manager = device.Activate(IAudioSessionManager2._iid_, 23, None).QueryInterface(IAudioSessionManager2)
            managers.append(manager)
        except COMError:
            continue
    return managers


def _session_meters(managers, stopped):
    meters = []
    for manager in managers:
        if stopped.is_set():
            break
        try:
            sessions = manager.GetSessionEnumerator()
            count = sessions.GetCount()
        except COMError:
            continue
        for session_index in range(count):
            if stopped.is_set():
                return meters
            try:
                session = sessions.GetSession(session_index).QueryInterface(IAudioSessionControl2)
                pid = session.GetProcessId()
                if pid and pid != getpid():
                    meters.append((pid, session, session.QueryInterface(IAudioMeterInformation)))
            except COMError:
                continue
    return meters


def _audible_processes(meters, stopped):
    audible = set()
    for pid, session, meter in meters:
        if stopped.is_set():
            break
        try:
            if meter.GetPeakValue() > 0.0001 and session.GetState() == 1:  # AudioSessionStateActive
                audible.add(pid)
        except COMError:
            continue
    return audible


def _sample_while_visible(stopped, samples, watched):
    try:
        CoInitializeEx(0)
    except OSError:
        return
    enumerator = None
    managers, meters = [], []
    next_device_scan = next_session_scan = 0.0
    last_active, expanded_active, last_display = set(), set(), set()
    recently_audible = {}
    try:
        while not stopped.is_set():
            try:
                if enumerator is None:
                    enumerator = CoCreateInstance(DEVICE_ENUMERATOR, interface=IMMDeviceEnumerator)
                now = monotonic()
                if now >= next_device_scan:
                    managers = _session_managers(enumerator, stopped)
                    next_device_scan = now + DEVICE_REFRESH_SECONDS
                    next_session_scan = now
                refresh_sessions = now >= next_session_scan
                if refresh_sessions:
                    meters = _session_meters(managers, stopped)
                    next_session_scan = now + SESSION_REFRESH_SECONDS
                active = _audible_processes(meters, stopped)
                if stopped.is_set():
                    break
                if active != last_active or refresh_sessions:
                    expanded_active = processes_with_ancestors(active) if active else set()
                    last_active = active
                recently_audible.update(dict.fromkeys(expanded_active & watched, now + DOT_HOLD_SECONDS))
                recently_audible = {pid: until for pid, until in recently_audible.items() if until > now}
                visible = set(recently_audible)
                if visible != last_display:
                    samples.put(visible)
                    last_display = visible
            except (COMError, OSError):
                enumerator = None
                next_device_scan = next_session_scan = 0.0
                recently_audible.clear()
                if last_display:
                    last_display = set()
                    samples.put(last_display)
            stopped.wait(POLL_SECONDS)
    finally:
        meters.clear()
        managers.clear()
        enumerator = None
        CoUninitialize()


class VisibleProcessActivity:
    def __init__(self, window, markers):
        self.window = window
        self.markers = markers
        self.displayed = set()
        self.stopped = None
        self.samples = None
        self.poll_job = None
        window.bind('<Map>', self._start, add='+')
        window.bind('<Unmap>', self._stop, add='+')
        window.bind('<Destroy>', self._stop, add='+')
        if window.winfo_ismapped():
            self._start()

    def _start(self, event=None):
        if (event is not None and event.widget is not self.window) or self.stopped is not None:
            return
        self.stopped = Event()
        self.samples = SimpleQueue()
        self._display(set())
        Thread(target=_sample_while_visible, args=(self.stopped, self.samples, self.markers.keys()), daemon=True).start()
        self._poll()

    def _stop(self, event):
        if event.widget is not self.window or self.stopped is None:
            return
        self.stopped.set()
        self.stopped = None
        self.window.after_cancel(self.poll_job)
        self.poll_job = None

    def _display(self, audible):
        changed = self.displayed ^ audible
        for pid in changed:
            self.markers[pid].configure(text=LIVE_DOT if pid in audible else '')
        self.displayed = audible

    def _poll(self):
        latest = None
        try:
            while True:
                latest = self.samples.get_nowait()
        except Empty:
            if latest is not None:
                self._display(latest)
        self.poll_job = self.window.after(100, self._poll)
