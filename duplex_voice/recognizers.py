"""What turns the user's voice into text, one session per conversation.

``WhisperSession`` recognizes an utterance when asked, on this machine.
``TranscribeSession`` streams the microphone to Amazon Transcribe for as long as
the conversation lasts and answers from the results that have arrived.

A session has ``feed(pcm)`` (every microphone frame), ``begin(keep)`` (an utterance
started; ``keep``: it continues the one before), ``await recognize(audio)`` -> ``{"text", "seconds"}`` (the utterance,
at a pause), ``await partial(audio)`` (the same while the voice goes on) and ``await close()``.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import numpy as np
from amazon_transcribe.client import TranscribeStreamingClient

# Here, not where it is first used: that is in the middle of a conversation, and the import takes a second or more
# (several on a container just started), in which the event loop is held and nobody's microphone is passed on.
from scipy.signal import resample_poly


class WhisperSession:
    def __init__(self, transcriber):
        self._transcriber = transcriber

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

    def __init__(self, region: str, profile: str | None, language: str = "ja-JP", sample_rate: int = 24_000, vocabulary: str | None = None):
        self.region, self.profile, self.language, self.sample_rate = region, profile, language, sample_rate
        self.vocabulary = vocabulary  # a custom vocabulary of the account's, by name: words to be heard as they are written there
        self.on_result: Callable[[float, float, str, bool], None] | None = None  # (start, end, text, partial): every result as it arrives, in stream time
        self._pending = np.zeros(0, dtype=np.float32)
        self._outbox: asyncio.Queue = asyncio.Queue()
        self._fed = 0.0  # seconds of audio given to the stream
        self._finals: list[tuple[float, str]] = []  # (end time, text)
        self._partial: tuple[float, str] | None = None
        self._changed = time.monotonic()
        self._since = 0.0  # where the utterance in progress began, in stream time
        self._task = asyncio.create_task(self._run())

    def feed(self, pcm: np.ndarray) -> None:
        g = int(np.gcd(self.RATE, self.sample_rate))
        self._pending = np.concatenate([self._pending, resample_poly(pcm, self.RATE // g, self.sample_rate // g)])
        self._fed += len(pcm) / self.sample_rate
        while len(self._pending) >= self.CHUNK:
            chunk, self._pending = self._pending[: self.CHUNK], self._pending[self.CHUNK :]
            self._outbox.put_nowait((np.clip(chunk, -1, 1) * 32767).astype("<i2").tobytes())

    @property
    def fed(self) -> float:
        """Seconds of audio given so far: the clock the results' times are on."""
        return self._fed

    def begin(self, keep: bool = False) -> None:
        if not keep:  # keep: what was said before the pause belongs to this utterance too
            self._since = self._fed - 0.6  # the voice began before it was noticed

    def _text(self) -> tuple[str, float, bool]:
        """The utterance in progress, how far into the stream it reaches, whether all of it is final."""
        finals = [(end, text) for end, text in self._finals if end > self._since]
        partial = self._partial if self._partial and self._partial[0] > self._since else None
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
                return {"text": text, "no_speech": 0.0, "seconds": waited}
            await asyncio.sleep(0.02)

    async def _run(self) -> None:
        try:
            credentials = await asyncio.get_running_loop().run_in_executor(None, aws_credentials, self.profile)
            client = TranscribeStreamingClient(region=self.region, credential_resolver=credentials)
            stream = await client.start_stream_transcription(
                language_code=self.language,
                media_sample_rate_hz=self.RATE,
                media_encoding="pcm",
                vocabulary_name=self.vocabulary,
            )
            sender = asyncio.create_task(self._send(stream))
            try:
                async for event in stream.output_stream:
                    for result in event.transcript.results:
                        text = result.alternatives[0].transcript if result.alternatives else ""
                        if self.on_result:
                            self.on_result(result.start_time, result.end_time, text, result.is_partial)
                        if result.is_partial:
                            if self._partial is None or self._partial[1] != text:
                                self._changed = time.monotonic()
                            self._partial = (result.end_time, text)
                        else:
                            self._finals.append((result.end_time, text))
                            self._finals, self._partial = self._finals[-50:], None
                            self._changed = time.monotonic()
            finally:
                sender.cancel()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the conversation goes on, deaf
            print(f"Amazon Transcribe: {type(error).__name__}: {error}", flush=True)

    async def _send(self, stream) -> None:
        while True:
            chunk = await self._outbox.get()
            if chunk is None:
                await stream.input_stream.end_stream()
                return
            await stream.input_stream.send_audio_event(audio_chunk=chunk)

    async def close(self) -> None:
        # Told that the audio is over, the stream ends by itself; cut off in the middle of a read, its client complains aloud.
        self._outbox.put_nowait(None)
        await asyncio.wait([self._task], timeout=3)
        self._task.cancel()
