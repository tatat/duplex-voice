"""A microphone packed as a browser packs it, and unpacked for the model and the ears."""

import numpy as np

from duplex_voice.room.opus import Packer, Unpacker


def test_what_is_packed_comes_back_a_frame_for_a_frame_and_sounds_as_it_did():
    tone = (9000 * np.sin(2 * np.pi * 440 * np.arange(24000) / 24000)).astype("<i2")
    packer, unpacker = Packer(), Unpacker()
    packets = [packet for at in range(0, len(tone), 480) for packet in packer.pack(tone[at : at + 480].tobytes())]
    assert len(packets) == 50 and 4000 < sum(map(len, packets)) < 8000  # a second at 48 kbps is 6000 bytes
    frames = [unpacker.unpack(packet) for packet in packets]
    assert all(frame is not None and len(frame) == 960 for frame in frames)  # 20 ms of 16-bit samples at 24 kHz each
    heard = np.frombuffer(b"".join(frame or b"" for frame in frames[5:]), dtype="<i2").astype(float)
    assert 8000 < np.abs(heard).max() < 10000
    spectrum = np.abs(np.fft.rfft(heard))
    assert abs(int(np.argmax(spectrum)) * 24000 / len(heard) - 440) < 5  # the same note


def test_what_is_no_packet_is_nothing_and_does_not_spoil_what_comes_after():
    packer, unpacker = Packer(), Unpacker()
    assert unpacker.unpack(b"") is None and unpacker.unpack(b"\xff" * 2000) is None
    unpacker.unpack(b"\x00")  # whatever a decoder makes of nonsense: nothing, or silence
    packets = [packet for _ in range(5) for packet in packer.pack(bytes(960))]
    assert all(len(unpacker.unpack(packet) or b"") == 960 for packet in packets)
