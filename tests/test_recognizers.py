"""Amazon Transcribe's stream, as the conversation keeps it: what happens when one ends before the conversation does."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from duplex_voice import recognizers
from duplex_voice.recognizers import TranscribeSession

FRAME = np.zeros(1440, dtype=np.float32)  # 60 ms of the microphone at 24 kHz: one chunk for the stream


def result(start: float, end: float, text: str, partial: bool) -> Any:
    heard = SimpleNamespace(start_time=start, end_time=end, is_partial=partial, alternatives=[SimpleNamespace(transcript=text)])
    return SimpleNamespace(transcript=SimpleNamespace(results=[heard]))


class Stream:
    """One stream: takes audio, and says what ``say`` puts in it; ``fail`` ends it with an error, ``end`` without one."""

    def __init__(self) -> None:
        self.taken = 0  # chunks
        self.ended = False
        self._events: asyncio.Queue = asyncio.Queue()
        self.input_stream = SimpleNamespace(send_audio_event=self._take, end_stream=self._end)
        self.output_stream = self._out()

    async def _take(self, audio_chunk: bytes) -> None:
        self.taken += 1

    async def _end(self) -> None:
        self.ended = True
        self._events.put_nowait(None)

    def say(self, *said: Any) -> None:
        self._events.put_nowait(result(*said))

    def fail(self, error: Exception) -> None:
        self._events.put_nowait(error)

    def end(self) -> None:
        self._events.put_nowait(None)

    async def _out(self):
        while (event := await self._events.get()) is not None:
            if isinstance(event, Exception):
                raise event
            yield event


class Service:
    """Amazon Transcribe: every stream begun is kept, in order; ``down`` and none can be begun."""

    def __init__(self) -> None:
        self.streams: list[Stream] = []
        self.asked = 0
        self.down = False

    def client(self, **_: Any) -> Any:
        return SimpleNamespace(start_stream_transcription=self._begin)

    async def _begin(self, **_: Any) -> Stream:
        self.asked += 1
        if self.down:
            raise ConnectionError("no way there")
        self.streams.append(Stream())
        return self.streams[-1]


@pytest.fixture
def service(monkeypatch) -> Service:
    made = Service()
    monkeypatch.setattr(recognizers, "TranscribeStreamingClient", made.client)
    monkeypatch.setattr(recognizers, "aws_credentials", lambda profile: None)
    monkeypatch.setattr(TranscribeSession, "RETRY", (0.01, 0.02))
    return made


async def until(what, seconds: float = 2.0) -> None:
    async with asyncio.timeout(seconds):
        while not what():
            await asyncio.sleep(0.005)


def listening() -> tuple[TranscribeSession, list, list]:
    """A session, what it was given of results, and what it said of its stream (why it was lost, "back")."""
    ears = TranscribeSession("ap-northeast-1", None)
    results: list = []
    told: list = []
    ears.on_result = lambda *heard: results.append(heard)
    ears.on_lost = told.append
    ears.on_back = lambda: told.append("back")
    return ears, results, told


def test_no_stream_is_begun_before_there_is_audio_for_it(service):
    async def scene() -> None:
        ears, _, _ = listening()
        await asyncio.sleep(0.05)
        assert service.asked == 0
        ears.feed(FRAME)
        await until(lambda: service.streams and service.streams[0].taken == 1)
        await ears.close()
        assert service.streams[0].ended and service.asked == 1  # told that the audio is over, and not followed by another

    asyncio.run(scene())


def test_a_stream_that_fails_is_followed_by_another_on_the_same_clock(service):
    async def scene() -> None:
        ears, results, told = listening()
        for _ in range(50):  # 3 s
            ears.feed(FRAME)
        await until(lambda: service.streams and service.streams[0].taken == 50)
        service.streams[0].say(1.0, 2.0, "こんにちは", False)
        service.streams[0].say(2.2, 2.9, "今日は", True)
        await until(lambda: len(results) == 2)
        service.streams[0].fail(RuntimeError("the stream broke"))
        await until(lambda: len(results) == 3)
        # What was only half made out stands as it was: nobody is left waiting for the rest of it.
        assert results[-1] == (2.2, 2.9, "今日は", False)
        ears.feed(FRAME)
        await until(lambda: len(service.streams) == 2 and service.streams[1].taken == 1)
        assert told == ["RuntimeError: the stream broke", "back"]
        service.streams[1].say(0.0, 0.06, "いい天気", False)  # the second stream's own time: it began 3 s in
        await until(lambda: len(results) == 4)
        assert results[-1] == (pytest.approx(3.0), pytest.approx(3.06), "いい天気", False)
        ears.begin()  # an utterance noticed now began 0.6 s ago: the break fell in the middle of it
        assert (await ears.partial(FRAME))["text"] == "今日はいい天気"
        await ears.close()

    asyncio.run(scene())


def test_a_stream_that_ends_by_itself_is_followed_by_another_only_when_there_is_audio(service):
    async def scene() -> None:
        ears, _, told = listening()
        ears.feed(FRAME)
        await until(lambda: service.streams and service.streams[0].taken == 1)
        service.streams[0].end()  # as the service does to a stream given nothing for a while
        await until(lambda: told == ["the stream ended"])
        await asyncio.sleep(0.1)
        assert service.asked == 1
        ears.feed(FRAME)
        await until(lambda: len(service.streams) == 2 and service.streams[1].taken == 1)
        await ears.close()

    asyncio.run(scene())


def test_paused_the_stream_is_ended_with_what_it_was_given_and_nobody_is_told_until_there_is_audio_again(service):
    async def scene() -> None:
        ears, results, told = listening()
        ears.feed(FRAME)
        await until(lambda: service.streams and service.streams[0].taken == 1)
        service.streams[0].say(0.0, 0.05, "こんにち", True)
        await until(lambda: len(results) == 1)
        ears.feed(FRAME)
        ears.pause()  # a microphone muted: what there is, and then no more
        await until(lambda: service.streams[0].ended)
        assert service.streams[0].taken == 2
        await until(lambda: len(results) == 2)
        assert results[1] == (0.0, 0.05, "こんにち", False)  # what it had half made out stands
        await asyncio.sleep(0.1)
        assert told == [] and service.asked == 1  # not lost, and none begun for nothing
        ears.pause()  # again, with no stream open: nothing to end, and none is opened to be ended
        await asyncio.sleep(0.05)
        assert service.asked == 1
        ears.feed(FRAME)  # unmuted
        await until(lambda: len(service.streams) == 2 and service.streams[1].taken == 1)
        assert told == []
        await ears.close()

    asyncio.run(scene())


def test_with_no_stream_only_the_last_of_the_audio_is_kept_and_it_is_said_once(service):
    async def scene() -> None:
        service.down = True
        ears, results, told = listening()
        for _ in range(500):  # 30 s
            ears.feed(FRAME)
        await until(lambda: service.asked >= 3)
        assert told == ["ConnectionError: no way there"]
        assert len(ears._outbox) == 166  # 10 s
        service.down = False
        await until(lambda: service.streams and service.streams[0].taken == 166)
        assert told == ["ConnectionError: no way there", "back"]
        service.streams[0].say(0.0, 1.0, "聞こえる", False)  # the stream's time begins where the audio it was given does
        await until(lambda: len(results) == 1)
        assert results[0] == (pytest.approx(30.0 - 166 * 0.06), pytest.approx(31.0 - 166 * 0.06), "聞こえる", False)
        await ears.close()

    asyncio.run(scene())


def test_a_sender_that_fails_ends_the_stream(service):
    async def scene() -> None:
        ears, _, told = listening()
        ears.feed(FRAME)
        await until(lambda: service.streams and service.streams[0].taken == 1)

        async def broken(audio_chunk: bytes) -> None:
            raise BrokenPipeError("the way there is gone")

        service.streams[0].input_stream.send_audio_event = broken
        ears.feed(FRAME)
        await until(lambda: len(service.streams) == 2)
        assert told == ["BrokenPipeError: the way there is gone", "back"]
        await ears.close()

    asyncio.run(scene())


def test_a_final_result_that_comes_late_for_the_last_utterance_is_not_the_next_ones(service, monkeypatch):
    async def scene() -> None:
        monkeypatch.setattr(TranscribeSession, "PATIENCE", 0.05)
        ears, results, _ = listening()
        for _ in range(50):  # 3 s: a question, and the quiet after it
            ears.feed(FRAME)
        await until(lambda: service.streams and service.streams[0].taken == 50)
        ears.begin()
        service.streams[0].say(0.5, 2.5, "富士山の高さは", True)
        await until(lambda: len(results) == 1)
        assert (await ears.recognize(FRAME))["text"] == "富士山の高さは"  # answered for as it stood
        for _ in range(5):  # 0.3 s later the next voice is noticed
            ears.feed(FRAME)
        ears.begin()
        service.streams[0].say(0.5, 2.9, "富士山の高さは？", False)  # the first one's final result, only now
        await until(lambda: len(results) == 2)
        assert (await ears.partial(FRAME))["text"] == ""
        service.streams[0].say(3.1, 3.3, "それと", True)
        await until(lambda: len(results) == 3)
        assert (await ears.partial(FRAME))["text"] == "それと"
        ears.begin(keep=True)  # going on after a pause: nothing of it is let go
        assert (await ears.partial(FRAME))["text"] == "それと"
        await ears.close()

    asyncio.run(scene())
