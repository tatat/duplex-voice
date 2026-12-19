"""The small things around the conversation: what is read out, what is told from an interruption, what goes over the wire."""

import base64
import json

import numpy as np

from duplex_voice.nova import speech, wire
from duplex_voice.nova.asides import Asides, is_loud


def frame(level: float, ms: int = 20) -> bytes:
    return (np.full(24 * ms, level * 32767)).astype(np.int16).tobytes()


LOUD, QUIET = frame(0.2), frame(0.0)


def test_what_the_model_writes_is_cut_for_reading_out():
    assert speech.pieces("こんにちは 今日は いい天気だね hello world です") == ["こんにちは、今日は、いい天気だね", "hello world、です"]
    assert speech.pieces("そうだね。うん！") == ["そうだね。", "うん！"]
    assert speech.pieces("   ") == []


def test_a_frame_with_a_voice_in_it():
    assert is_loud(LOUD) and not is_loud(QUIET) and not is_loud(b"")


def test_a_sound_while_the_voice_is_not_playing_cuts_in_on_nothing():
    asides = Asides()
    for _ in range(50):
        asides.feed(LOUD, playing=False)
    assert not asides.meant


def test_a_short_sound_while_the_voice_plays_is_not_meant_to_cut_in():
    asides = Asides()
    for _ in range(10):  # 0.2 s of voice
        asides.feed(LOUD, playing=True)
    for _ in range(26):  # then quiet: it is over
        asides.feed(QUIET, playing=True)
    assert not asides.meant and not asides.sounding


def test_a_sound_that_lasts_while_the_voice_plays_is_meant_once():
    asides = Asides()
    for _ in range(34):
        asides.feed(LOUD, playing=True)
    assert not asides.meant
    asides.feed(LOUD, playing=True)  # 0.7 s: meant
    assert asides.meant
    asides.meant = False  # (as whoever puts the voice down does)
    for _ in range(50):
        asides.feed(LOUD, playing=True)  # the same sound going on
    assert not asides.meant


def test_events_for_the_wire():
    start, said, end = wire.text("line", "USER", "やあ", interactive=True)
    assert start["contentStart"] == {
        "promptName": "prompt",
        "contentName": "line",
        "type": "TEXT",
        "interactive": True,
        "role": "USER",
        "textInputConfiguration": {"mediaType": "text/plain"},
    }
    assert said == {"textInput": {"promptName": "prompt", "contentName": "line", "content": "やあ"}}
    assert end == {"contentEnd": {"promptName": "prompt", "contentName": "line"}}
    start, result, _ = wire.tool_result("use-1", {"answer": "富士山"}, "tool-1")
    assert start["contentStart"]["toolResultInputConfiguration"]["toolUseId"] == "use-1" and start["contentStart"]["role"] == "TOOL"
    assert json.loads(result["toolResult"]["content"]) == {"answer": "富士山"} and "富士山" in result["toolResult"]["content"]
    assert base64.b64decode(wire.audio(b"\x01\x02")["audioInput"]["content"]) == b"\x01\x02"
    assert base64.b64decode(wire.SILENCE["audioInput"]["content"]) == bytes(960)
