from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from time import monotonic

import numpy as np
import sounddevice as sd
import soundfile as sf
import soxr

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


def load_clip(path: Path, sample_rate: int) -> np.ndarray:
    audio, original_rate = sf.read(path, dtype='float32', always_2d=True)
    if audio.shape[1] > 2:
        audio = audio.mean(axis=1, keepdims=True)
    np.nan_to_num(audio, copy=False, posinf=0, neginf=0)
    if original_rate != sample_rate and len(audio):
        audio = soxr.resample(audio, original_rate, sample_rate, quality='HQ')
    if not len(audio):
        raise ValueError('音频文件没有可播放的采样。')
    return np.ascontiguousarray(audio)


@dataclass
class Playback:
    samples: np.ndarray
    loop: bool
    position: int = 0

    @property
    def finished(self):
        return self.position >= len(self.samples)

    def take(self, frames):
        length = len(self.samples)
        position = self.position
        end = position + frames
        loop = self.loop
        if loop and end > length:
            chunk = self.samples[(np.arange(frames) + position) % length]
            self.position = end % length
        else:
            chunk = self.samples[position:end]
            self.position = position + len(chunk)
            if loop:
                self.position %= length
        return chunk


class AudioBuffer:
    """A short bounded buffer between independently clocked audio streams."""

    def __init__(self, sample_rate, channels):
        self.samples = np.empty((sample_rate // 5, channels), dtype=np.float32)
        self.prefill = sample_rate * 3 // 100
        self.position = 0
        self.size = 0
        self.primed = False
        self.lock = Lock()

    def write(self, source):
        capacity = len(self.samples)
        source = source[-capacity:]
        if source.shape[1] > self.samples.shape[1]:
            source = source.mean(axis=1, keepdims=True, dtype=np.float32)
        with self.lock:
            dropped = max(0, self.size + len(source) - capacity)
            self.position = (self.position + dropped) % capacity
            self.size -= dropped
            start = (self.position + self.size) % capacity
            first = min(len(source), capacity - start)
            self.samples[start:start + first] = source[:first]
            self.samples[:len(source) - first] = source[first:]
            self.size += len(source)

    def read_into(self, output):
        output.fill(0)
        capacity = len(self.samples)
        with self.lock:
            if not self.primed and self.size < min(self.prefill, len(output) * 3):
                return
            count = min(len(output), self.size)
            first = min(count, capacity - self.position)
            output[:first] = self.samples[self.position:self.position + first]
            output[first:count] = self.samples[:count - first]
            self.position = (self.position + count) % capacity
            self.size -= count
            self.primed = count == len(output)


def peak(samples: np.ndarray) -> float:
    return max(float(samples.max()), -float(samples.min()))


@dataclass(frozen=True)
class SystemInput:
    capture: SystemAudioCapture
    buffer: AudioBuffer


class Mixer:
    def __init__(self):
        self.stream = None
        self.preview_stream = None
        self.monitor_stream = None
        self.system_inputs: dict[int | None, SystemInput] = {}
        self.monitor_sources = (True, True, False)  # Microphone, preset, system audio.
        # The UI replaces these maps; audio callbacks read a stable snapshot.
        self.clips = {}
        self.preview_clips = {}
        self.mic_gain = 1.0
        self.clip_gain = 0.65
        self.system_gain = 0.75
        self.levels = (0.0, 0.0)
        self.clipping_until = 0.0
        self.glitch_until = 0.0
        self._mix_stereo = False
        self._monitor_buffer = None

    def start(self, microphone: Device, output: Device, *, sample_rate=None, input_channels=None, input_dtype='float32'):
        settings = sd.WasapiSettings(auto_convert=True)
        sample_rates = (sample_rate,) if sample_rate is not None else dict.fromkeys(
            (output.sample_rate, microphone.sample_rate, 48000, 44100)
        )
        self._mix_stereo = input_channels == 2 and output.channels == 2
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
        for pid in process_ids:
            source = previous.get(pid)
            if source is None:
                rate = int(self.stream.samplerate)
                buffer = AudioBuffer(rate, self.stream.channels[1])
                capture = SystemAudioCapture(rate, buffer.write, pid)
                capture.start()
                source = SystemInput(capture, buffer)
            inputs[pid] = source
        self.system_inputs = inputs
        for pid in previous.keys() - inputs.keys():
            previous[pid].capture.stop()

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

    def play(self, path, samples: np.ndarray, loop: bool):
        if self.stream.channels[1] == 1 and samples.shape[1] == 2:
            samples = samples.mean(axis=1, keepdims=True)
        clips = self.clips.copy()
        clips.pop(path, None)
        clips[path] = Playback(samples, loop)
        self.clips = clips

    def play_preview(self, path, samples: np.ndarray, output: Device):
        if output.channels == 1 and samples.shape[1] == 2:
            samples = samples.mean(axis=1, keepdims=True)
        previous = self.preview_clips
        clips = previous.copy()
        clips.pop(path, None)
        clips[path] = Playback(samples, False)
        self.preview_clips = clips
        if self.preview_stream is not None:
            return

        def render(outdata, frames, _time, _status):
            outdata.fill(0)
            self._mix_presets(self.preview_clips, outdata, frames)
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

    def _mix_presets(self, clips, outdata, frames, monitor_audio=None):
        gain = self.clip_gain
        for clip in clips.values():
            if clip.finished:
                continue
            preset = clip.take(frames) * gain
            outdata[:len(preset)] += preset
            if monitor_audio is not None:
                monitor_audio[:len(preset)] += preset

    def _mix(self, indata, outdata, frames, _time, status):
        monitor = self._monitor_buffer
        monitor_audio = np.zeros_like(outdata) if monitor is not None else None
        monitor_mic, monitor_clip, monitor_system = self.monitor_sources

        mic = indata
        if indata.shape[1] > 1 and not self._mix_stereo:
            mic = indata.mean(axis=1, dtype=np.float32, keepdims=True)
        gain = self.mic_gain / 32768 if indata.dtype == np.int16 else self.mic_gain
        np.multiply(mic, gain, out=outdata, dtype=np.float32)
        mic_peak = peak(outdata)
        if monitor_audio is not None and monitor_mic:
            monitor_audio[:] = outdata

        self._mix_presets(self.clips, outdata, frames, monitor_audio if monitor_clip else None)

        system = self.system_inputs
        if system:
            desktop = np.empty_like(outdata)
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
