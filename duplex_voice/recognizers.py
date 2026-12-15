"""What turns the user's voice into text, one session per conversation.

``WhisperSession`` recognizes an utterance when asked, on this machine.
``TranscribeSession`` streams the microphone to Amazon Transcribe for as long as
the conversation lasts and answers from the results that have arrived. A stream
that ends before the conversation does is followed by another: ``on_lost(why)``
when the first one fails, ``on_back()`` when there is one again.

A session has ``feed(pcm)`` (every microphone frame), ``begin(keep)`` (an utterance
started; ``keep``: it continues the one before), ``await recognize(audio)`` -> ``{"text", "seconds"}`` (the utterance,
at a pause), ``await partial(audio)`` (the same while the voice goes on) and ``await close()``.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Callable

import numpy as np
from amazon_transcribe.client import TranscribeStreamingClient

# Here, not where it is first used: that is in the middle of a conversation, and the import takes a second or more
# (several on a container just started), in which the event loop is held and nobody's microphone is passed on.
from scipy.signal import resample_poly


class WhisperSession:
    def __init__(self, transcriber):
        self._transcriber = transcriber
        self.on_lost: Callable[[str], None] | None = None  # never called: there is no stream to lose
        self.on_back: Callable[[], None] | None = None

    def feed(self, pcm: np.ndarray) -> None:
        pass

    def begin(self, keep: bool = False) -> None:
        pass

    async def recognize(self, audio: np.ndarray) -> dict:
        return await self._transcriber(audio, "ja")

    partial = recognize

    async def close(self) -> None:
        pass


def aws_credentials(profile: str | None):
    """What botocore finds for the profile: it knows more kinds of sign-in than the streaming library."""
    from amazon_transcribe.auth import StaticCredentialResolver

    from .aws import exported as export

    exported = export(profile)
    return StaticCredentialResolver(exported["AccessKeyId"], exported["SecretAccessKey"], exported.get("SessionToken"))


class TranscribeSession:
    RATE = 16_000
    CHUNK = 960  # 60 ms a message
    SETTLE = 1.2  # a partial result is taken only when it has not changed for this long: they arrive in bursts
    PATIENCE = 2.5
    BACKLOG = 10.0  # seconds of audio kept for a stream that is not taking it (none is open, or it is slow): the oldest goes first
    RETRY = (0.5, 10.0)  # between one stream's end and the next one's beginning: from, and doubling up to
    STEADY = 30.0  # a stream that lasted this long was a good one: after it, the waits begin again from the shortest

    def __init__(self, region: str, profile: str | None, language: str = "ja-JP", sample_rate: int = 24_000, vocabulary: str | None = None):
        self.region, self.profile, self.language, self.sample_rate = region, profile, language, sample_rate
        self.vocabulary = vocabulary  # a custom vocabulary of the account's, by name: words to be heard as they are written there
        self.on_result: Callable[[float, float, str, bool], None] | None = None  # (start, end, text, partial): every result as it arrives, in stream time
        self.on_lost: Callable[[str], None] | None = None  # (why): the stream ended by itself; called once, however many tries follow
        self.on_back: Callable[[], None] | None = None  # there is a stream again
        self._pending = np.zeros(0, dtype=np.float32)
        # (where the chunk begins, in seconds of all the audio given; the chunk), for the stream to take
        self._outbox: deque[tuple[float, bytes]] = deque(maxlen=int(self.BACKLOG * self.RATE / self.CHUNK))
        self._audio = asyncio.Event()  # there is something in the outbox, or there will be no more
        self._chunks = 0  # made so far
        self._offset = 0.0  # what the stream now open calls 0, in seconds of all the audio given
        self._closed = False
        self._paused = False  # no more audio for now (pause): the stream open is ended, and none opened until there is some
        self._fed = 0.0  # seconds of audio given to the stream
        self._finals: list[tuple[float, str]] = []  # (end time, text)
        self._partial: tuple[float, float, str] | None = None  # (start, end, text)
        self._changed = time.monotonic()
        self._since = 0.0  # where the utterance in progress began, in stream time
        self._given = 0.0  # up to where the stream had been given when an utterance was last answered for
        self._task = asyncio.create_task(self._run())

    def pause(self) -> None:
        """No more audio comes for a while (a microphone muted): the stream is told so once it has taken what there is,
        and ends with what it made of it. Nothing is lost by that, and nobody is told: the next audio opens another."""
        self._paused = True
        self._audio.set()

    def feed(self, pcm: np.ndarray) -> None:
        self._paused = False
        g = int(np.gcd(self.RATE, self.sample_rate))
        self._pending = np.concatenate([self._pending, resample_poly(pcm, self.RATE // g, self.sample_rate // g)])
        self._fed += len(pcm) / self.sample_rate
        while len(self._pending) >= self.CHUNK:
            chunk, self._pending = self._pending[: self.CHUNK], self._pending[self.CHUNK :]
            self._outbox.append((self._chunks * self.CHUNK / self.RATE, (np.clip(chunk, -1, 1) * 32767).astype("<i2").tobytes()))
            self._chunks += 1
            self._audio.set()

    @property
    def fed(self) -> float:
        """Seconds of audio given so far: the clock the results' times are on."""
        return self._fed

    def begin(self, keep: bool = False) -> None:
        if not keep:  # keep: what was said before the pause belongs to this utterance too
            # The voice began before it was noticed; but not before the last utterance was answered for: a final
            # result for that one, which may come only now and reaches into those 0.6 s, is not this one's.
            self._since = max(self._fed - 0.6, self._given)

    def _text(self) -> tuple[str, float, bool]:
        """The utterance in progress, how far into the stream it reaches, whether all of it is final."""
        finals = [(end, text) for end, text in self._finals if end > self._since]
        partial = self._partial[1:] if self._partial and self._partial[1] > self._since else None
        parts = finals + ([partial] if partial else [])
        return "".join(text for _, text in parts), max((end for end, _ in parts), default=0.0), partial is None

    async def partial(self, audio: np.ndarray) -> dict:
        return {"text": self._text()[0], "seconds": 0.0}

    async def recognize(self, audio: np.ndarray) -> dict:
        began, target = time.monotonic(), self._fed - 0.6
        while True:
            text, reach, final = self._text()
            waited = time.monotonic() - began
            settled = final or time.monotonic() - self._changed >= self.SETTLE
            if (text and reach >= target and settled) or waited > self.PATIENCE:
                self._given = self._fed
                return {"text": text, "no_speech": 0.0, "seconds": waited}
            await asyncio.sleep(0.02)

    async def _run(self) -> None:
        """One stream after another, until the conversation is over."""
        wait, lost = self.RETRY[0], False
        while not self._closed:
            # A stream given no audio is ended by the service after a few seconds: none is opened until there is some.
            await self._audio.wait()
            if self._closed:
                return
            if self._paused and not self._outbox:
                self._audio.clear()  # woken to be paused, with nothing to say: until there is audio again
                continue
            began = time.monotonic()

            def opened() -> None:
                nonlocal lost
                if lost and self.on_back:
                    self.on_back()
                lost = False

            try:
                await self._stream(opened)
                why = "the stream ended"
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - whatever ended it, the next one is tried
                why = f"{type(error).__name__}: {error}"
            if self._closed:
                return
            if self._paused:  # ended because it was told to: not lost
                self._settle()
                continue
            print(f"Amazon Transcribe: {why}", flush=True)
            self._settle()
            if not lost and self.on_lost:
                self.on_lost(why)
            lost = True
            if time.monotonic() - began >= self.STEADY:
                wait = self.RETRY[0]
            await asyncio.sleep(wait)
            wait = min(wait * 2, self.RETRY[1])

    def _settle(self) -> None:
        """The stream is gone, and what it had only half made out will not be finished: it stands as it is."""
        if self._partial is None:
            return
        (start, end, text), self._partial = self._partial, None
        self._finals = [*self._finals, (end, text)][-50:]
        self._changed = time.monotonic()
        if self.on_result:
            self.on_result(start, end, text, False)

    async def _stream(self, opened: Callable[[], None]) -> None:
        """One stream, until it ends: by itself, on an error from either direction, or told that the audio is over."""
        credentials = await asyncio.get_running_loop().run_in_executor(None, aws_credentials, self.profile)
        client = TranscribeStreamingClient(region=self.region, credential_resolver=credentials)
        stream = await client.start_stream_transcription(
            language_code=self.language,
            media_sample_rate_hz=self.RATE,
            media_encoding="pcm",
            vocabulary_name=self.vocabulary,
        )
        opened()
        sender, reader = asyncio.create_task(self._send(stream)), asyncio.create_task(self._read(stream))
        try:
            # The sender returns only when the audio is over, and the stream then ends by itself: the reader is the one waited for.
            done, _ = await asyncio.wait({sender, reader}, return_when=asyncio.FIRST_COMPLETED)
            if reader not in done:
                sender.result()
                await reader
            reader.result()
        finally:
            for task in (sender, reader):
                task.cancel()
            await asyncio.gather(sender, reader, return_exceptions=True)

    async def _read(self, stream) -> None:
        async for event in stream.output_stream:
            for result in event.transcript.results:
                text = result.alternatives[0].transcript if result.alternatives else ""
                start, end = result.start_time + self._offset, result.end_time + self._offset
                if self.on_result:
                    self.on_result(start, end, text, result.is_partial)
                if result.is_partial:
                    if self._partial is None or self._partial[2] != text:
                        self._changed = time.monotonic()
                    self._partial = (start, end, text)
                else:
                    self._finals.append((end, text))
                    self._finals, self._partial = self._finals[-50:], None
                    self._changed = time.monotonic()

    async def _send(self, stream) -> None:
        sent = 0  # chunks, to this stream
        while True:
            await self._audio.wait()
            if not self._outbox:
                if self._closed or self._paused:
                    await stream.input_stream.end_stream()
                    return
                self._audio.clear()
                continue
            at, chunk = self._outbox.popleft()
            # The stream counts only what it was given: its time and the conversation's differ by what went before it,
            # and by whatever was dropped while it was not taking any.
            self._offset = at - sent * self.CHUNK / self.RATE
            await stream.input_stream.send_audio_event(audio_chunk=chunk)
            sent += 1

    async def close(self) -> None:
        # Told that the audio is over, the stream ends by itself; cut off in the middle of a read, its client complains aloud.
        self._closed = True
        self._audio.set()
        await asyncio.wait([self._task], timeout=3)
        self._task.cancel()
