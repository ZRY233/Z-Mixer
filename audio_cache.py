"""Bounded, shared decoding for presets and local previews."""
from collections import OrderedDict
from concurrent.futures import Future
from io import BytesIO
from pathlib import Path
from threading import Condition, Thread

import numpy as np
import soundfile as sf
import soxr

from stream_audio import MAX_CLIP_BYTES, StreamSource


def load_clip(path: Path | BytesIO, sample_rate: int) -> np.ndarray | StreamSource:
    with sf.SoundFile(path) as file:
        original_rate = file.samplerate
        channels = file.channels if file.channels <= 2 else 1
        frames = (file.frames * sample_rate + original_rate // 2) // original_rate
        if max(file.frames * file.channels, frames * channels) * 4 > MAX_CLIP_BYTES:
            source = path.getvalue() if isinstance(path, BytesIO) else path
            return StreamSource(source, sample_rate, channels, max(1, frames))
        audio = file.read(dtype='float32', always_2d=True)
    if audio.shape[1] > 2:
        audio = audio.mean(axis=1, keepdims=True)
    np.nan_to_num(audio, copy=False, posinf=0, neginf=0)
    if original_rate != sample_rate and len(audio):
        audio = soxr.resample(audio, original_rate, sample_rate, quality='HQ')
    if not len(audio):
        raise ValueError('音频文件没有可播放的采样。')
    return np.ascontiguousarray(audio)


def _signature(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


class AudioCache:
    """The workers own all file I/O, including checking a cache hit for changes."""

    def __init__(self, max_bytes=128 * 1024**2, workers=2, max_pending=32, decoder=load_clip, prepare=None):
        self.max_bytes = max_bytes
        self.size = 0
        self._entries = OrderedDict()
        self._decoder = decoder
        self._prepare = prepare
        self._workers = workers
        self._max_pending = max_pending
        self._condition = Condition()
        self._jobs = {}
        self._waiting = OrderedDict()
        self._closed = False
        self._started = False

    def request(self, path, sample_rate, source=None):
        # In-memory previews use the immutable catalog entry (including its SHA-256) as path.
        key = (path, sample_rate)
        with self._condition:
            if self._closed:
                raise RuntimeError('音频解码已停止。')
            if key in self._jobs:
                return self._jobs[key]
            future = Future()
            if len(self._waiting) >= self._max_pending:
                future.set_exception(ValueError('等待解码的音频过多，请稍后重试。'))
                return future
            if not self._started:
                for index in range(self._workers):
                    Thread(target=self._worker, name=f'Z-Mixer decode {index}', daemon=True).start()
                self._started = True
            self._jobs[key] = future
            self._waiting[key] = source
            self._condition.notify()
            return future

    def retain(self, wanted):
        """Drop queued work with no remaining mix or preview subscriber."""
        with self._condition:
            for key in tuple(self._waiting):
                if self._jobs[key] not in wanted:
                    del self._waiting[key]
                    self._jobs.pop(key).cancel()

    def close(self):
        with self._condition:
            self._closed = True
            self.retain(set())
            self._entries.clear()
            self.size = 0
            self._condition.notify_all()

    def _worker(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._waiting)
                if self._closed:
                    return
                key, source = self._waiting.popitem(last=False)
                future = self._jobs[key]
                if not future.set_running_or_notify_cancel():
                    del self._jobs[key]
                    continue
            try:
                samples = self._decode(key, source)
            except Exception as error:
                with self._condition:
                    del self._jobs[key]
                future.set_exception(error)
            else:
                with self._condition:
                    del self._jobs[key]
                future.set_result(samples)
                del samples
            # Don't pin the last large result or a BytesIO while waiting for work.
            del future, source

    def _decode(self, key, source):
        path, rate = key
        version = _signature(path) if source is None else None
        with self._condition:
            entry = self._entries.pop(key, None)
            if entry is not None:
                if entry[0] == version:
                    self._entries[key] = entry
                    return entry[1]
                self.size -= entry[2]

        samples = self._decoder(path if source is None else source, rate)
        # Online catalog previews are not local presets.
        result = self._prepare(samples, rate) if self._prepare and source is None else samples
        if source is None and version != _signature(path):
            raise ValueError('解码期间音频文件已更改，请重新播放。')
        if isinstance(samples, StreamSource):
            return result
        samples.setflags(write=False)
        with self._condition:
            if not self._closed and samples.nbytes <= min(self.max_bytes, MAX_CLIP_BYTES):
                while self.size + samples.nbytes > self.max_bytes:
                    _, (_, _, evicted_bytes) = self._entries.popitem(last=False)
                    self.size -= evicted_bytes
                self._entries[key] = version, result, samples.nbytes
                self.size += samples.nbytes
        return result
