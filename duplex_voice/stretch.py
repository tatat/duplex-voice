"""Speech made faster without raising its pitch, a piece at a time (WSOLA).

Short windows of the voice are laid over one another closer together than they
were; each is taken from where it best continues the one before, so the
waveform's periods line up and the voice does not turn rough.
"""

from __future__ import annotations

import numpy as np


class Stretch:
    def __init__(self, rate: float, sample_rate: int = 24_000):
        self.n = int(0.030 * sample_rate) // 2 * 2  # a window: 30 ms
        self.out_hop = self.n // 2
        self.in_hop = round(self.out_hop * rate)
        self.seek = int(0.008 * sample_rate)  # how far from its place a window may be taken
        self.window = np.hanning(self.n + 1)[:-1].astype(np.float32)  # halves that sum to one
        self.reset()

    def reset(self) -> None:
        self.buffer = np.zeros(0, dtype=np.float32)
        self.base = 0  # where in the voice the buffer begins
        self.count = 0  # windows laid so far
        self.last = -1  # where the last one was taken from
        self.tail = np.zeros(self.out_hop, dtype=np.float32)

    def _at(self, start: int, length: int) -> np.ndarray:
        return self.buffer[start - self.base : start - self.base + length]

    def feed(self, pcm: bytes) -> bytes:
        """More of the voice (16-bit PCM) in, as much of the faster voice as is settled out."""
        return _pcm(self._lay(np.frombuffer(pcm, dtype=np.int16).astype(np.float32)))

    def _lay(self, samples: np.ndarray, end: int | None = None) -> np.ndarray:
        """``samples`` taken in, and the windows there is enough of the voice for laid: none from ``end`` on, if given."""
        self.buffer = np.concatenate([self.buffer, samples])
        out = []
        while True:
            place = self.count * self.in_hop
            if place + self.seek + self.n > self.base + len(self.buffer) or (end is not None and place >= end):
                break
            if self.last < 0:
                start = place
            else:
                follows = self._at(self.last + self.out_hop, self.out_hop)  # what came next, as it was
                low = max(place - self.seek, self.base)
                span = self._at(low, place + self.seek - low + self.out_hop)
                start = low + int(np.argmax(np.correlate(span, follows, "valid")))
            frame = self._at(start, self.n) * self.window
            out.append(self.tail + frame[: self.out_hop])
            self.tail = frame[self.out_hop :].copy()
            self.last = start
            self.count += 1
            keep = min(self.last, self.count * self.in_hop - self.seek)
            if keep > self.base:
                self.buffer = self.buffer[keep - self.base :]
                self.base = keep
        return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)

    def flush(self) -> bytes:
        """The end of an utterance: the rest of it, which waited for more to follow, and a clean slate."""
        end, before = self.base + len(self.buffer), self.count
        # Quiet stands in for what would have followed, so the last windows can be laid too.
        rest = np.concatenate([self._lay(np.zeros(self.seek + self.n, dtype=np.float32), end), self.tail])
        whole = -(-end * self.out_hop // self.in_hop)  # how long the utterance is, made faster
        self.reset()
        return _pcm(rest[: max(0, whole - before * self.out_hop)])


def _pcm(samples: np.ndarray) -> bytes:
    return np.clip(samples, -32768, 32767).astype(np.int16).tobytes()
