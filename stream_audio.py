"""Long clips use independent cursors backed by bounded, non-blocking read-ahead."""
from collections import deque
from dataclasses import dataclass
from io import BytesIO
from threading import Event, Thread
from weakref import ref

import numpy as np
import soundfile as sf
import soxr


MAX_CLIP_BYTES = 32 * 1024**2


@dataclass(frozen=True)
class StreamSource:
    source: object
    rate: int
    channels: int
    frames: int

    def __len__(self):
        return self.frames

    def blocks(self):
        source = BytesIO(self.source) if isinstance(self.source, bytes) else self.source
        with sf.SoundFile(source) as file:
            resampler = None
            if file.samplerate != self.rate:
                resampler = soxr.ResampleStream(file.samplerate, self.rate, self.channels)
            # Bound both input and output blocks, including high upsampling ratios.
            size = max(1, min(8192, 16384 // file.channels, 8192 * file.samplerate // self.rate))
            while True:
                block = file.read(size, dtype='float32', always_2d=True)
                final = len(block) < size or file.tell() >= file.frames
                if file.channels > 2:
                    block = block.mean(axis=1, keepdims=True)
                np.nan_to_num(block, copy=False, posinf=0, neginf=0)
                if resampler is not None:
                    block = resampler.resample_chunk(block, last=final)
                if len(block) or final:
                    yield block, final
                if final:
                    return


class StreamPlayback:
    def __init__(self, samples, loop):
        self.samples = samples
        self.preset_gain = 1.0
        self.loop = loop
        self.position = 0
        self.finished = False
        self.error = None
        self.blocks = deque()
        self.offset = 0
        self.released = Event()

    def take(self, frames, scratch):
        # Only the callback removes blocks. A slow disk produces silence, never a wait.
        chunk = scratch[:frames, :self.samples.channels]
        written = 0
        while written < frames and self.blocks and not self.finished:
            block, final = self.blocks[0]
            n = min(frames - written, len(block) - self.offset)
            chunk[written:written+n] = block[self.offset:self.offset+n]
            written += n
            self.offset += n
            self.position += n
            if self.offset == len(block):
                self.blocks.popleft()
                self.offset = 0
                if final:
                    if not self.loop:
                        self.finished = True
                    else:
                        self.position = 0
        return chunk[:written]


class StreamPump:
    """One background reader per mixer, shared by preview and mix, independent of Tk."""
    def __init__(self):
        self.incoming = deque()
        self.wake = Event()
        self.stopped = False
        self.thread = None

    def play(self, source, loop):
        cursor = StreamPlayback(source, loop)
        self.incoming.append(ref(cursor))
        if self.thread is None:
            self.thread = Thread(target=self._run, daemon=True, name='Z-Mixer stream')
            self.thread.start()
        self.wake.set()
        return cursor

    def release(self, cursors):
        # Windows can refuse a move to the recycle bin while libsndfile has a handle.
        active = [c for c in cursors if isinstance(c, StreamPlayback)]
        if active:
            for cursor in active:
                cursor.finished = True
            self.wake.set()
            for cursor in active:
                cursor.released.wait(.25)

    def close(self):
        self.stopped = True
        self.wake.set()
        if self.thread:
            self.thread.join(.25)

    def _run(self):
        readers = {}
        try:
            while not self.stopped:
                while self.incoming:
                    key = self.incoming.popleft()
                    item = key()
                    if item is not None:
                        readers[key] = None
                    del item
                busy = False
                for key, reader in tuple(readers.items()):
                    cursor = key()
                    if cursor is None or cursor.finished:
                        if reader is not None:
                            reader.close()
                        del readers[key]
                        if cursor is not None:
                            cursor.released.set()
                        del cursor
                        continue
                    try:
                        if len(cursor.blocks) >= 8:
                            continue
                        if reader is None:
                            if cursor.blocks and not cursor.loop:
                                continue
                            reader = readers[key] = cursor.samples.blocks()
                        block, final = next(reader)
                        if final:
                            reader.close()
                            readers[key] = None
                        cursor.blocks.append((block, final))
                        busy = True
                    except Exception as error:
                        cursor.error = str(error)
                        cursor.finished = True
                    finally:
                        del cursor
                if not busy:
                    self.wake.wait(.025 if readers else None)
                    self.wake.clear()
        finally:
            for key, reader in readers.items():
                if reader is not None:
                    reader.close()
                cursor = key()
                if cursor is not None:
                    cursor.released.set()
