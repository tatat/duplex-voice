"""A reply cut into phrases to speak, and a voice made faster."""

import asyncio

import numpy as np
import pytest

from duplex_voice.nova.speech import paced
from duplex_voice.stretch import Stretch
from duplex_voice.text import phrases


def cut(*deltas: str) -> list[str]:
    async def gather() -> list[str]:
        async def stream():
            for delta in deltas:
                yield delta

        return [unit async for unit in phrases(stream())]

    return asyncio.run(gather())


def test_a_reply_is_cut_at_its_first_pause_and_then_by_the_sentence():
    assert cut("そうだね、今日は", "いい天気。散歩に", "行こう、どこか。") == ["そうだね、", "今日はいい天気。", "散歩に行こう、どこか。"]


def test_an_aside_is_not_spoken_whatever_punctuation_it_holds():
    assert cut("そうだね。（少し考えて。うなずく）いいと思う。") == ["そうだね。", "いいと思う。"]
    assert cut("うん、（間", "を置いて。", "）そうしよう。") == ["うん、", "そうしよう。"]


def test_what_stands_before_an_aside_being_written_is_not_held_back():
    async def gather() -> list[str]:
        seen: list[str] = []

        async def stream():
            yield "そうだね。（少し"
            seen.append("asked for more")
            yield "考えて）いいよ。"

        async for unit in phrases(stream()):
            seen.append(unit)
        return seen

    assert asyncio.run(gather()) == ["そうだね。", "asked for more", "いいよ。"]


def test_a_parenthesis_never_closed_is_text_after_all():
    assert cut("これは（" + "あ" * 70 + "。", "そうだね。") == ["これは" + "あ" * 70 + "。", "そうだね。"]


def tone(seconds: float, rate: int = 24_000) -> bytes:
    return (np.sin(2 * np.pi * 220 * np.arange(round(seconds * rate)) / rate) * 12_000).astype(np.int16).tobytes()


@pytest.mark.parametrize("seconds", [0.005, 0.02, 0.1, 1.0])
def test_a_voice_made_faster_is_there_to_its_end(seconds):
    voice = tone(seconds)
    faster = np.frombuffer(paced(voice, 1.25), dtype=np.int16)
    assert abs(len(faster) - len(voice) / 2 / 1.25) <= 2
    if seconds >= 0.1:  # the end is the voice still, not quiet put in its place
        assert np.abs(faster[-len(faster) // 5 :]).max() > 6_000


def test_a_voice_made_faster_piece_by_piece_is_the_same_voice():
    voice, stretch = tone(0.5), Stretch(1.25)
    pieces = b"".join(stretch.feed(voice[at : at + 960]) for at in range(0, len(voice), 960)) + stretch.flush()
    assert pieces == paced(voice, 1.25)
    assert stretch.feed(b"") == b"" and stretch.flush() == b""  # and the slate is clean


def test_a_signed_request_names_what_it_sends(monkeypatch):
    import hashlib
    from types import SimpleNamespace

    from duplex_voice import aws
    from duplex_voice.tts import Voicevox

    frozen = SimpleNamespace(access_key="AKIDEXAMPLE", secret_key="secret", token=None)
    found = SimpleNamespace(get_frozen_credentials=lambda: frozen)
    monkeypatch.setattr(aws, "session", lambda profile: SimpleNamespace(get_credentials=lambda: found))
    engine = Voicevox("https://abc.lambda-url.ap-northeast-1.on.aws")
    for body in (None, b'{"a": 1}'):
        signed = engine._sign("ap-northeast-1", "POST", f"{engine.url}/synthesis?speaker=3", body, {"Content-Type": "application/json"})
        assert signed["X-Amz-Content-SHA256"] == hashlib.sha256(body or b"").hexdigest()
        assert "x-amz-content-sha256" in signed["Authorization"].split("SignedHeaders=")[1].split(",")[0]


def test_a_polly_request_given_up_keeps_its_slot_until_it_is_over():
    import threading

    from duplex_voice.tts import Polly

    async def scene() -> None:
        polly = Polly("ap-northeast-1", None)
        polly._slots = asyncio.Semaphore(1)
        let_go, begun = threading.Event(), threading.Event()

        def slow() -> str:
            begun.set()
            let_go.wait(5)
            return "first"

        first = asyncio.ensure_future(polly._call(slow))
        await asyncio.get_running_loop().run_in_executor(None, begun.wait)
        first.cancel()  # the reply it was for was cut in on
        second = asyncio.ensure_future(polly._call(lambda: "second"))
        await asyncio.sleep(0.1)
        assert not second.done()  # Polly is still at the first: the second does not go beside it
        let_go.set()
        assert await second == "second"

    asyncio.run(scene())
