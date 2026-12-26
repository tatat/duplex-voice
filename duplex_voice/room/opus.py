"""A microphone as its page's browser packed it (Opus, a packet for each 20 ms): unpacked here for the model and the
ears, which take samples; and packed, for whatever stands in for a page (the room's script, the tests)."""

from __future__ import annotations

import av
import numpy as np

RATE = 24_000  # of the samples, here and on the page
FRAME = 480  # samples in 20 ms
PACKET = 1275  # bytes: no Opus packet of one frame is longer


class Unpacker:
    """One page's packets, in the order they come, as 16-bit samples at RATE. (The decoder keeps what it heard: one for each page.)"""

    def __init__(self) -> None:
        self._decoder = self._open()

    @staticmethod
    def _open() -> av.AudioCodecContext:
        decoder = av.AudioCodecContext.create("libopus", "r")
        decoder.sample_rate, decoder.layout = 48_000, "mono"
        decoder.open()
        return decoder

    def unpack(self, packet: bytes) -> bytes | None:
        """The samples of a packet; None for what is no packet (and what comes after it is unpacked afresh)."""
        if not packet or len(packet) > PACKET:
            return None
        try:
            frames = self._decoder.decode(av.Packet(packet))
        except av.FFmpegError:
            self._decoder = self._open()
            return None
        if not frames:
            return None
        samples = np.concatenate([frame.to_ndarray()[0] for frame in frames])
        # The decoder gives 48 kHz whatever was packed: there is nothing above what RATE holds in what was packed at
        # RATE, so every other sample is all of it.
        return samples[:: frames[0].sample_rate // RATE].astype("<i2").tobytes()


class Packer:
    """16-bit samples at RATE, a frame at a time, as a browser packs them."""

    def __init__(self, bit_rate: int = 48_000) -> None:
        self._encoder = av.AudioCodecContext.create("libopus", "w")
        self._encoder.sample_rate, self._encoder.layout, self._encoder.format, self._encoder.bit_rate = RATE, "mono", "s16", bit_rate
        self._encoder.options = {"frame_duration": "20"}
        self._encoder.open()
        self._at = 0

    def pack(self, frame: bytes) -> list[bytes]:
        """The packets made of a frame of FRAME samples (one, once the encoder has begun)."""
        samples = np.frombuffer(frame, dtype="<i2").reshape(1, -1)
        audio = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
        audio.sample_rate, audio.pts = RATE, self._at
        self._at += samples.shape[1]
        return [bytes(packet) for packet in self._encoder.encode(audio)]
