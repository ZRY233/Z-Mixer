"""Playback cursors and requests shared by the mix and preview paths."""
from dataclasses import dataclass

import numpy as np

from audio_cache import AudioCache
from preset_level import prepare_preset


@dataclass
class Playback:
    samples: np.ndarray
    loop: bool
    position: int = 0
    preset_gain: float = 1.0

    @property
    def finished(self):
        return self.position >= len(self.samples)

    def take(self, frames, scratch=None):
        length = len(self.samples)
        position = self.position
        end = position + frames
        loop = self.loop
        if loop and end > length:
            if scratch is None:
                scratch = np.empty((frames, self.samples.shape[1]), dtype=self.samples.dtype)
            chunk = scratch[:frames, :self.samples.shape[1]]
            tail = length - position
            chunk[:tail] = self.samples[position:]
            filled = min(length, frames)
            chunk[tail:filled] = self.samples[:filled - tail]
            # Tile a complete cycle by doubling, even for one-frame loops.
            while filled < frames:
                count = min(filled, frames - filled)
                chunk[filled:filled + count] = chunk[:count]
                filled += count
            self.position = end % length
        else:
            chunk = self.samples[position:end]
            self.position = position + len(chunk)
            if loop:
                self.position %= length
        return chunk


class PlaybackController:
    """UI-thread state. Only requests still present when decoding finishes can play."""

    def __init__(self, mixer, cache=None):
        self.mixer = mixer
        self.cache = cache or AudioCache(prepare=prepare_preset)
        self.pending = {}
        self.preview_pending = {}
        self.hotkey_previews = set()

    def _prune(self):
        self.hotkey_previews.intersection_update(self.preview_pending.keys() | self.mixer.preview_clips.keys())
        self.cache.retain(set(self.pending.values()) | set(self.preview_pending.values()))

    def request(self, path, rate, *, parallel, preview=False, source=None, hotkey=False):
        pending = self.preview_pending if preview else self.pending
        if not parallel:
            same = pending.get(path)
            pending.clear()
            if same is not None:
                pending[path] = same
            if preview:
                # Reuse the open device while replacing a preview.
                self.mixer.preview_clips = {}
            else:
                self.mixer.clips = {}
            # Make room for the newest request even if the queue was full.
            self._prune()
        pending.pop(path, None)
        pending[path] = self.cache.request(path, rate, source)
        if preview:
            if hotkey:
                self.hotkey_previews.add(path)
            else:
                self.hotkey_previews.discard(path)

    @staticmethod
    def _latest(clips, pending):
        if pending:
            path = next(reversed(pending))
            last = pending[path]
            pending.clear()
            pending[path] = last
            return {}
        if clips:
            path = next(reversed(clips))
            return {path: clips[path]}
        return {}

    def keep_latest(self):
        self.mixer.clips = self._latest(self.mixer.clips, self.pending)
        self.mixer.preview_clips = self._latest(self.mixer.preview_clips, self.preview_pending)
        self._prune()

    def stop(self, paths, *, mixed=True, preview=True):
        if mixed:
            for path in paths:
                self.pending.pop(path, None)
            self.mixer.clips = {k: v for k, v in self.mixer.clips.items() if k not in paths}
        if preview:
            for path in paths:
                self.preview_pending.pop(path, None)
            self.mixer.preview_clips = {k: v for k, v in self.mixer.preview_clips.items() if k not in paths}
            if not self.mixer.preview_clips and not self.preview_pending:
                self.mixer.stop_preview()
        self._prune()

    def stop_mix(self):
        self.pending.clear()
        self.mixer.clips = {}
        self._prune()

    def close(self):
        self.pending.clear()
        self.preview_pending.clear()
        self.hotkey_previews.clear()
        self.cache.close()
        self.mixer.stop_preview()

    @staticmethod
    def ready(pending):
        for path, future in tuple(pending.items()):
            if not future.done() or pending.get(path) is not future:
                continue
            del pending[path]
            if not future.cancelled():
                yield path, future.exception() or future.result()
