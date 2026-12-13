from dataclasses import dataclass
from threading import Lock
from time import monotonic

import numpy as np
import sounddevice as sd

from playback import Playback
from preset_level import Preset
from stream_audio import StreamPump, StreamSource
from system_audio import SystemAudioCapture


@dataclass(frozen=True)
class Device:
    index: int
    name: str
    channels: int
    sample_rate: int


def audio_devices() -> tuple[list[Device], list[Device], int, int]:
    wasapi = next((api for api in sd.query_hostapis() if api['name'] == 'Windows WASAPI'), None)
    if wasapi is None:
        return [], [], -1, -1

    inputs, outputs = [], []
    devices = sd.query_devices()
    for index in wasapi['devices']:
        info = devices[index]
        for key, endpoints in (('max_input_channels', inputs), ('max_output_channels', outputs)):
            if info[key]:
                endpoints.append(Device(index, info['name'], min(info[key], 2), int(info['default_samplerate'])))
    return inputs, outputs, wasapi['default_input_device'], wasapi['default_output_device']


def preview_output_device(outputs: list[Device], default_index: int) -> Device | None:
    virtual_names = ('virtual', '虚拟', 'loopback', 'steam streaming', 'nvidia broadcast', 'voicemeeter', 'vb-audio')
    local = [device for device in outputs if not any(name in device.name.casefold() for name in virtual_names)]
    default = next((device for device in local if device.index == default_index), None)
    if default is not None:
        return default
    headphones = ('headphone', 'headset', '耳机')
    return next((device for device in local if any(name in device.name.casefold() for name in headphones)),
                next(iter(local), None))


class AudioBuffer:
    """A short bounded buffer between independently clocked audio streams."""

    def __init__(self, sample_rate, channels):
        self.samples = np.empty((sample_rate // 5, channels), dtype=np.float32)
        self.prefill = sample_rate * 3 // 100
        self.position = 0
        self.size = 0
        self.primed = False
        self.lock = Lock()
        self._mono = np.empty((len(self.samples), 1), dtype=np.float32) if channels == 1 else None

    def write(self, source):
        capacity = len(self.samples)
        source = source[-capacity:]
        with self.lock:
            if source.shape[1] > self.samples.shape[1]:
                mono = self._mono[:len(source)]
                np.add(source[:, 0], source[:, 1], dtype=np.float32, out=mono[:, 0])
                mono *= 0.5
                source = mono
            dropped = max(0, self.size + len(source) - capacity)
            self.position = (self.position + dropped) % capacity
            self.size -= dropped
            start = (self.position + self.size) % capacity
            first = min(len(source), capacity - start)
            self.samples[start:start + first] = source[:first]
            if first < len(source):
                self.samples[:len(source) - first] = source[first:]
            self.size += len(source)

    def read_into(self, output):
        capacity = len(self.samples)
        with self.lock:
            if not self.primed and self.size < min(self.prefill, len(output) * 3):
                output.fill(0)
                return
            count = min(len(output), self.size)
            first = min(count, capacity - self.position)
            output[:first] = self.samples[self.position:self.position + first]
            if first < count:
                output[first:count] = self.samples[:count - first]
            if count < len(output):
                output[count:].fill(0)
            self.position = (self.position + count) % capacity
            self.size -= count
            self.primed = count == len(output)


def peak(samples: np.ndarray) -> float:
    return max(float(samples.max()), -float(samples.min()))


@dataclass(frozen=True)
class SystemInput:
    capture: SystemAudioCapture
    buffer: AudioBuffer


class MixBuffers:
    """Private to one output callback. WASAPI can change the block size at runtime."""

    def __init__(self, channels=2, frames=2048):
        self._allocate(channels, frames)

    def _allocate(self, channels, frames):
        self.work = np.empty((frames, channels), dtype=np.float32)
        self.monitor = np.empty_like(self.work)
        self.loop = np.empty((frames, 2), dtype=np.float32)

    def reserve(self, frames, channels):
        if frames > len(self.work) or channels != self.work.shape[1]:
            self._allocate(channels, max(len(self.work), 1 << (frames - 1).bit_length()))


class Mixer:
    def __init__(self):
        self.stream = None
        self.preview_stream = None
        self.monitor_stream = None
        self.system_inputs: dict[int | None, SystemInput] = {}
        self._retiring = []
        self.monitor_sources = (True, True, False)  # Microphone, preset, system audio.
        # The UI replaces these maps; audio callbacks read a stable snapshot.
        self.clips = {}
        self.preview_clips = {}
        self.mic_gain = 1.0
        self.clip_gain = 0.65
        self.normalize_presets = False
        self.system_gain = 0.75
        self.levels = (0.0, 0.0)
        self.clipping_until = 0.0
        self.glitch_until = 0.0
        self._mix_stereo = False
        self._monitor_buffer = None
        self._buffers = MixBuffers()
        self.stream_pump = StreamPump()

    def start(self, microphone: Device, output: Device, *, sample_rate=None, input_channels=None, input_dtype='float32'):
        settings = sd.WasapiSettings(auto_convert=True)
        sample_rates = (sample_rate,) if sample_rate is not None else dict.fromkeys(
            (output.sample_rate, microphone.sample_rate, 48000, 44100)
        )
        self._mix_stereo = input_channels == 2 and output.channels == 2
        self._buffers.reserve(2048, output.channels)
        self.levels = (0.0, 0.0)
        self.clipping_until = self.glitch_until = 0.0
        for rate in sample_rates:
            stream = None
            try:
                stream = sd.Stream(
                    device=(microphone.index, output.index),
                    channels=(input_channels or microphone.channels, output.channels),
                    samplerate=rate,
                    dtype=(input_dtype, 'float32'),
                    extra_settings=(settings, settings),
                    callback=self._mix,
                )
                stream.start()
            except sd.PortAudioError as error:
                last_error = error
                if stream is not None:
                    stream.close()
            else:
                self.stream = stream
                return
        raise last_error

    def stop(self):
        self.clips = {}
        self.set_system_audio(())
        self.stop_monitor()
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.abort()
            finally:
                stream.close()
        self.levels = (0.0, 0.0)

    def set_system_audio(self, process_ids: tuple[int | None, ...]):
        previous = self.system_inputs
        if previous.keys() == set(process_ids):
            return
        inputs = {}
        try:
            for pid in dict.fromkeys(process_ids):
                source = previous.get(pid)
                if source is None:
                    rate = int(self.stream.samplerate)
                    buffer = AudioBuffer(rate, self.stream.channels[1])
                    capture = SystemAudioCapture(rate, buffer.write, pid)
                    capture.start()
                    source = SystemInput(capture, buffer)
                inputs[pid] = source
        except Exception:
            self._retire(inputs, previous)
            raise
        self.system_inputs = inputs
        self._retire(previous, inputs)

    def _retire(self, previous, current):
        for pid in previous.keys() - current.keys():
            capture = previous[pid].capture
            capture.stop()
            self._retiring.append(capture)

    def reap_captures(self, timeout=0):
        if self._retiring:
            # No waiting during UI refresh. Only application exit gets a shared time budget.
            deadline = monotonic() + timeout
            self._retiring = [capture for capture in self._retiring
                              if not capture.wait_stopped(max(0, deadline - monotonic()))]

    def start_monitor(self, output: Device):
        rate = int(self.stream.samplerate)
        buffer = AudioBuffer(rate, output.channels)

        def render(outdata, _frames, _time, _status):
            buffer.read_into(outdata)
            np.clip(outdata, -1, 1, out=outdata)

        stream = sd.OutputStream(device=output.index, channels=output.channels, samplerate=rate,
                                 dtype='float32', latency='low',
                                 extra_settings=sd.WasapiSettings(auto_convert=True), callback=render)
        try:
            stream.start()
        except sd.PortAudioError:
            stream.close()
            raise
        self.monitor_stream = stream
        self._monitor_buffer = buffer

    def stop_monitor(self):
        self._monitor_buffer = None
        stream, self.monitor_stream = self.monitor_stream, None
        if stream is not None:
            stream.close()

    def _cursor(self, samples, loop):
        preset = samples if isinstance(samples, Preset) else None
        if preset is not None:
            samples = preset.samples
        if isinstance(samples, StreamSource):
            cursor = self.stream_pump.play(samples, loop)
        else:
            cursor = Playback(samples, loop)
        if preset is not None:
            cursor.preset_gain = preset.gain
        return cursor

    def play(self, path, samples: np.ndarray | StreamSource | Preset, loop: bool):
        clips = self.clips.copy()
        clips.pop(path, None)
        clips[path] = self._cursor(samples, loop)
        self.clips = clips

    def play_preview(self, path, samples: np.ndarray | StreamSource | Preset, output: Device, *, loop=False):
        clips = self.preview_clips.copy()
        clips.pop(path, None)
        clips[path] = self._cursor(samples, loop)
        self.resume_preview(clips, output)

    def resume_preview(self, clips, output: Device):
        previous = self.preview_clips
        self.preview_clips = clips
        if self.preview_stream is not None:
            return

        buffers = MixBuffers(output.channels)

        def render(outdata, frames, _time, _status):
            buffers.reserve(frames, outdata.shape[1])
            outdata.fill(0)
            self._mix_presets(self.preview_clips, outdata, frames, buffers)
            np.clip(outdata, -1.0, 1.0, out=outdata)

        stream = None
        try:
            stream = sd.OutputStream(device=output.index, channels=output.channels,
                                     samplerate=output.sample_rate, dtype='float32',
                                     extra_settings=sd.WasapiSettings(auto_convert=True), callback=render)
            stream.start()
        except sd.PortAudioError:
            self.preview_clips = previous
            if stream is not None:
                stream.close()
            raise
        self.preview_stream = stream

    def stop_preview(self):
        self.preview_clips = {}
        stream, self.preview_stream = self.preview_stream, None
        if stream is not None:
            stream.close()

    def _mix_presets(self, clips, outdata, frames, buffers, monitor_audio=None):
        volume = self.clip_gain
        normalize = self.normalize_presets
        for clip in clips.values():
            if clip.finished:
                continue
            samples = clip.take(frames, buffers.loop)
            if not len(samples):
                continue
            gain = volume * clip.preset_gain if normalize else volume
            preset = buffers.work[:len(samples)]
            if samples.shape[1] > preset.shape[1]:
                np.add(samples[:, 0], samples[:, 1], out=preset[:, 0])
                preset *= 0.5 * gain
            else:
                np.multiply(samples, gain, out=preset)
            outdata[:len(preset)] += preset
            if monitor_audio is not None:
                monitor_audio[:len(preset)] += preset

    def _mix(self, indata, outdata, frames, _time, status):
        if not frames:
            return
        buffers = self._buffers
        buffers.reserve(frames, outdata.shape[1])
        monitor = self._monitor_buffer
        monitor_audio = buffers.monitor[:frames] if monitor is not None else None
        monitor_mic, monitor_clip, monitor_system = self.monitor_sources

        gain = self.mic_gain / 32768 if indata.dtype == np.int16 else self.mic_gain
        if indata.shape[1] == 2 and not self._mix_stereo:
            np.add(indata[:, 0], indata[:, 1], dtype=np.float32, out=outdata[:, 0])
            outdata[:, 0] *= 0.5 * gain
            if outdata.shape[1] == 2:
                outdata[:, 1] = outdata[:, 0]
        else:
            np.multiply(indata, gain, out=outdata, dtype=np.float32)
        mic_peak = peak(outdata)
        if monitor_audio is not None:
            if monitor_mic:
                monitor_audio[:] = outdata
            else:
                monitor_audio.fill(0)

        self._mix_presets(self.clips, outdata, frames, buffers, monitor_audio if monitor_clip else None)

        system = self.system_inputs
        if system:
            desktop = buffers.work[:frames]
            system_gain = self.system_gain
            for source in system.values():
                source.buffer.read_into(desktop)
                desktop *= system_gain
                outdata += desktop
                if monitor_audio is not None and monitor_system:
                    monitor_audio += desktop

        output_peak = peak(outdata)
        if output_peak > 1.0:
            self.clipping_until = monotonic() + 1.0
            np.clip(outdata, -1.0, 1.0, out=outdata)
        if monitor_audio is not None:
            np.clip(monitor_audio, -1.0, 1.0, out=monitor_audio)
            monitor.write(monitor_audio)
        if status:
            self.glitch_until = monotonic() + 1.0
        self.levels = (mic_peak, min(output_peak, 1.0))
