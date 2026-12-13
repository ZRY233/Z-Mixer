"""Coalesce Core Audio endpoint notifications before rebuilding the PortAudio snapshot."""
from queue import SimpleQueue

from comtypes import COMError, COMObject, CoCreateInstance
import sounddevice as sd

from process_activity import DEVICE_ENUMERATOR, IMMDeviceEnumerator, IMMNotificationClient


class _Notifications(COMObject):
    _com_interfaces_ = [IMMNotificationClient]

    def __init__(self, events):
        super().__init__()
        self.events = events

    def OnDeviceStateChanged(self, device, state):
        self.events.put(True)
        return 0

    def OnDeviceAdded(self, device):
        self.events.put(True)
        return 0

    OnDeviceRemoved = OnDeviceAdded

    def OnDefaultDeviceChanged(self, flow, role, device):
        if flow == 0 and role == 0:
            self.events.put(False)
        return 0

    def OnPropertyValueChanged(self, device, key):
        return 0


class DeviceWatch:
    def __init__(self):
        self.events = SimpleQueue()
        self.deadline = None
        self.changed = False
        # Registration does not own a COM reference. Keep one until unregistering.
        self.callback = _Notifications(self.events).QueryInterface(IMMNotificationClient)
        self.enumerator = None
        try:
            enumerator = CoCreateInstance(DEVICE_ENUMERATOR, interface=IMMDeviceEnumerator)
            enumerator.RegisterEndpointNotificationCallback(self.callback)
            self.enumerator = enumerator
        except COMError:
            pass  # Manual refresh remains available.

    def poll(self, now, running):
        while not self.events.empty():
            topology = self.events.get_nowait()
            if topology or not running:
                self.changed = True
                self.deadline = now + .55
        if self.changed and now >= self.deadline:
            self.changed = False
            return True
        return False

    def close(self):
        if self.enumerator is not None:
            try:
                self.enumerator.UnregisterEndpointNotificationCallback(self.callback)
            except COMError:
                pass
            self.enumerator = None
        self.callback = None


def reset_audio_devices():
    # Stock Windows PortAudio builds cannot refresh WASAPI in place. The caller
    # must close every PortAudio stream before invalidating its device indices.
    if sd._initialized:
        sd._terminate()
    sd._initialize()
