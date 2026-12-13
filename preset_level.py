"""Measure each preset once, outside the real-time mixer."""
from dataclasses import dataclass
from math import sqrt

import numpy as np
import soundfile as sf

from stream_audio import StreamSource


@dataclass(frozen=True)
class Preset:
    samples: np.ndarray | StreamSource
    gain: float


def _measure(blocks, rate):
    # Compare active 100 ms windows. Count stereo channels together so the
    # balance is preserved and dual-mono sounds match their mono originals.
    window = max(1, rate // 10)
    levels = []
    lengths = []
    peak = 0.0
    for block in blocks:
        if not len(block):
            continue
        peak = max(peak, float(block.max()), -float(block.min()))
        end = len(block) // window * window
        if end:
            rows = block[:end].reshape(end // window, -1)
            levels.extend(np.einsum('ij,ij->i', rows, rows, dtype=np.float64) / rows.shape[1])
            lengths.extend([window] * len(rows))
        if end < len(block):
            tail = block[end:].reshape(-1)
            levels.append(np.einsum('i,i->', tail, tail, dtype=np.float64) / tail.size)
            lengths.append(len(block) - end)
    if not levels or peak < .0001:
        return 1.0
    powers = np.asarray(levels)
    weights = np.asarray(lengths)
    active = powers > 1e-7
    if not active.any():
        return 1.0
    active &= powers >= np.average(powers[active], weights=weights[active]) * .1
    rms = sqrt(np.average(powers[active], weights=weights[active]))
    # Target -20 dBFS RMS before the slider. Limit boost and leave peak headroom.
    return min(.1 / rms, 16.0, .97 / peak)


def _excerpts(file):
    # Sample the beginning, middle and end without decoding an entire long file.
    size = min(file.frames, max(1, file.samplerate // 2), max(1, 65536 // file.channels))
    for offset in np.linspace(0, file.frames - size, 12, dtype=np.int64):
        file.seek(int(offset))
        block = file.read(size, dtype='float32', always_2d=True)
        if file.channels > 2:
            block = block.mean(axis=1, keepdims=True)
        np.nan_to_num(block, copy=False, posinf=0, neginf=0)
        yield block


def prepare_preset(samples, rate):
    if isinstance(samples, StreamSource):
        try:
            with sf.SoundFile(samples.source) as file:
                gain = _measure(_excerpts(file), file.samplerate) if file.seekable() else 1.0
        except sf.SoundFileError:
            # A decoder can support sequential playback but reject random seeks.
            gain = 1.0
    else:
        gain = _measure((samples,), rate)
    return Preset(samples, gain)
