"""Text in, PCM at 24 kHz out: VOICEVOX over its HTTP API, or Amazon Polly."""

from __future__ import annotations

import asyncio
import io
import json
import time
from datetime import datetime
from urllib.parse import quote, urlencode

import aiohttp
import numpy as np
from yarl import URL

SAMPLE_RATE = 24_000


class Voicevox:
    """The engine at ``url``. Behind an AWS Lambda function URL (``….lambda-url.REGION.on.aws``) the requests
    are signed with the AWS identity, since such a URL lets in only those the account allows."""

    def __init__(self, url: str = "http://127.0.0.1:50021", speed: float = 1.1, profile: str | None = None, segment: float = 0.7):
        self.url, self.speed, self.profile = url.rstrip("/"), speed, profile
        # Seconds of voice the engine makes at a time when asked for it in pieces (0: never asked so).
        # Shorter starts sooner but takes longer in all: on a slow machine the voice would then run dry.
        self.segment = segment
        self._pieces: bool | None = None if segment else False  # whether the engine can (0.26 on); None: not yet known
        self.region = self.url.split(".lambda-url.")[1].split(".")[0] if ".lambda-url." in self.url else None
        self._http: aiohttp.ClientSession | None = None
        self._credentials, self._renew = None, 0.0

    def _session(self) -> aiohttp.ClientSession:
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        return self._http

    def _sign(self, method: str, url: str, body: bytes | None, headers: dict) -> dict:
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        from botocore.credentials import Credentials

        from . import aws

        # By the wall clock, and before the credentials themselves run out. Not time.monotonic(): a Runtime
        # container may be started ahead and paused, and that clock does not move while it waits, so what was
        # fetched at start would be used long after it had expired.
        if self._credentials is None or time.time() > self._renew:
            found = aws.exported(self.profile)
            self._credentials = Credentials(found["AccessKeyId"], found["SecretAccessKey"], found.get("SessionToken"))
            self._renew = time.time() + 300
            if found.get("Expiration"):
                self._renew = min(self._renew, datetime.fromisoformat(found["Expiration"]).timestamp() - 120)
        request = AWSRequest(method=method, url=url, data=body, headers=headers)
        SigV4Auth(self._credentials, "lambda", self.region).add_auth(request)
        return dict(request.headers)

    async def _call(self, method: str, path: str, params: dict | None = None, body: bytes | None = None) -> bytes:
        url = f"{self.url}{path}" + ("?" + urlencode(params, quote_via=quote) if params else "")
        headers = {"Content-Type": "application/json"} if body is not None else {}
        if self.region:
            headers = await asyncio.get_running_loop().run_in_executor(None, self._sign, method, url, body, headers)
        # The address exactly as it was signed.
        async with self._session().request(method, URL(url, encoded=True), data=body, headers=headers) as response:
            response.raise_for_status()
            return await response.read()

    async def version(self) -> str:
        return json.loads(await self._call("GET", "/version"))

    async def speakers(self) -> list[dict]:
        """``[{"id", "name"}]``: every style of every character."""
        data = json.loads(await self._call("GET", "/speakers"))
        return [
            {"id": style["id"], "name": f"{speaker['name']}（{style['name']}）"}
            for speaker in data for style in speaker["styles"] if style.get("type", "talk") in ("talk", "streaming_talk")  # the latter: what 0.26 calls them
        ]

    async def _query(self, text: str, speaker: int) -> bytes:
        """How ``text`` is to be read, as the engine works it out and this app wants it said."""
        query = json.loads(await self._call("POST", "/audio_query", {"text": text, "speaker": speaker}))
        query.update(
            outputSamplingRate=SAMPLE_RATE, outputStereo=False, speedScale=self.speed,
            prePhonemeLength=0.03, postPhonemeLength=0.12,
        )
        return json.dumps(query).encode()

    async def synthesize(self, text: str, speaker: int) -> np.ndarray:
        """float32 audio at 24 kHz."""
        import soundfile as sf

        wav = await self._call("POST", "/synthesis", {"speaker": speaker}, await self._query(text, speaker))
        audio, rate = sf.read(io.BytesIO(wav), dtype="float32", always_2d=True)
        if rate != SAMPLE_RATE:
            raise RuntimeError(f"VOICEVOX answered at {rate} Hz")
        return audio[:, 0]

    async def stream(self, text: str, speaker: int):
        """The same in pieces as they are made, where the engine makes pieces (0.26 on); else in one."""
        if self._pieces is False:
            yield await self.synthesize(text, speaker)
            return
        body = await self._query(text, speaker)
        url = f"{self.url}/streaming_synthesis?" + urlencode({"speaker": speaker, "segment_length": self.segment}, quote_via=quote)
        headers = {"Content-Type": "application/json"}
        if self.region:
            headers = await asyncio.get_running_loop().run_in_executor(None, self._sign, "POST", url, body, headers)
        async with self._session().post(URL(url, encoded=True), data=body, headers=headers) as response:
            if response.status in (404, 405) and self._pieces is None:  # an older engine
                self._pieces = False
            else:
                response.raise_for_status()
                self._pieces = True
                # A WAV as it is written: 44 bytes that say what it is (16 bits, one channel, at the rate asked for), then the samples.
                held, head = b"", 44
                async for chunk in response.content.iter_any():
                    held += chunk
                    if head:
                        if len(held) < head:
                            continue
                        held, head = held[head:], 0
                    whole = len(held) - len(held) % 2
                    if whole >= SAMPLE_RATE // 5 * 2:  # a fifth of a second at least: not a message per packet
                        yield np.frombuffer(held[:whole], dtype=np.int16).astype(np.float32) / 32768
                        held = held[whole:]
                whole = len(held) - len(held) % 2
                if whole and not head:
                    yield np.frombuffer(held[:whole], dtype=np.int16).astype(np.float32) / 32768
                return
        yield await self.synthesize(text, speaker)

    async def close(self) -> None:
        if self._http is not None and not self._http.closed:
            await self._http.close()


class Polly:
    """Amazon Polly's Japanese voices, neural and standard. A speaker is a place in ``speakers()``."""

    LEAD = 0.03  # seconds of quiet kept before the voice: Polly begins with about 0.1

    def __init__(self, region: str, profile: str | None, speed: float = 1.1, language: str = "ja-JP"):
        self.region, self.profile, self.speed, self.language = region, profile, speed, language
        self._client, self._expires = None, None
        self._voices: list[dict] | None = None
        self._slots = None  # Polly refuses more than a few neural requests at once

    def _polly(self):
        """A client on what the AWS CLI would sign with, asked again shortly before that runs out."""
        import subprocess
        from datetime import datetime, timedelta, timezone

        import boto3
        from botocore.config import Config

        now = datetime.now(timezone.utc)
        if self._client is None or (self._expires and now > self._expires - timedelta(minutes=5)):
            from .aws import exported as export

            exported = export(self.profile)
            self._expires = datetime.fromisoformat(exported["Expiration"]) if exported.get("Expiration") else None
            self._client = boto3.client(
                "polly", region_name=self.region, config=Config(retries={"max_attempts": 8, "mode": "standard"}), aws_access_key_id=exported["AccessKeyId"],
                aws_secret_access_key=exported["SecretAccessKey"], aws_session_token=exported.get("SessionToken"),
            )
        return self._client

    async def _call(self, function, *args):
        import asyncio

        self._slots = self._slots or asyncio.Semaphore(4)
        async with self._slots:
            return await asyncio.get_running_loop().run_in_executor(None, function, *args)

    async def version(self) -> str:
        return f"Amazon Polly ({self.region}, {len(await self.speakers())} voices)"

    async def speakers(self) -> list[dict]:
        if self._voices is None:
            found = await self._call(lambda: self._polly().describe_voices(LanguageCode=self.language)["Voices"])
            gender, kinds = {"Female": "女性", "Male": "男性"}, {"neural": "ニューラル", "standard": "スタンダード"}
            pairs = sorted(  # the neural voices first: the better ones, and the page starts with the first
                ((engine, v) for v in found for engine in v["SupportedEngines"] if engine in kinds),
                key=lambda pair: (pair[0] != "neural", pair[1]["Id"]),
            )
            self._voices = [
                {"id": n, "voice": v["Id"], "engine": engine,
                 "name": f"{v['Id']}（{gender.get(v['Gender'], v['Gender'])}・{kinds[engine]}）"}
                for n, (engine, v) in enumerate(pairs)
            ]
        return [{"id": v["id"], "name": v["name"]} for v in self._voices]

    async def synthesize(self, text: str, speaker: int) -> np.ndarray:
        """float32 audio at 24 kHz."""
        import soundfile as sf
        from xml.sax.saxutils import escape

        await self.speakers()
        chosen = self._voices[speaker if 0 <= speaker < len(self._voices) else 0]
        native = SAMPLE_RATE if chosen["engine"] == "neural" else 22_050  # the most each engine gives
        ssml = f'<speak><prosody rate="{round(self.speed * 100)}%">{escape(text)}</prosody></speak>'

        def request() -> bytes:
            return self._polly().synthesize_speech(
                Engine=chosen["engine"], VoiceId=chosen["voice"], LanguageCode=self.language,
                OutputFormat="ogg_vorbis", SampleRate=str(native), Text=ssml, TextType="ssml",
            )["AudioStream"].read()

        audio, rate = sf.read(io.BytesIO(await self._call(request)), dtype="float32", always_2d=True)
        audio = audio[:, 0]
        if rate != SAMPLE_RATE:
            from scipy.signal import resample_poly

            g = int(np.gcd(SAMPLE_RATE, rate))
            audio = resample_poly(audio, SAMPLE_RATE // g, rate // g).astype(np.float32)
        loud = np.flatnonzero(np.abs(audio) > 0.01)
        return audio[max(0, loud[0] - int(self.LEAD * SAMPLE_RATE)) :] if len(loud) else audio

    async def stream(self, text: str, speaker: int):
        """float32 audio at 24 kHz in pieces, as Polly sends them: the first can play while the rest is made.

        Polly streams raw PCM at 16 kHz at most, which is brought to 24 kHz here.
        """
        import asyncio
        from xml.sax.saxutils import escape

        from scipy.signal import resample_poly

        await self.speakers()
        chosen = self._voices[speaker if 0 <= speaker < len(self._voices) else 0]
        ssml = f'<speak><prosody rate="{round(self.speed * 100)}%">{escape(text)}</prosody></speak>'
        loop, pieces = asyncio.get_running_loop(), asyncio.Queue()

        def request() -> None:
            try:
                body = self._polly().synthesize_speech(
                    Engine=chosen["engine"], VoiceId=chosen["voice"], LanguageCode=self.language,
                    OutputFormat="pcm", SampleRate="16000", Text=ssml, TextType="ssml",
                )["AudioStream"]
                for chunk in body.iter_chunks(3200):  # 100 ms
                    loop.call_soon_threadsafe(pieces.put_nowait, chunk)
                loop.call_soon_threadsafe(pieces.put_nowait, None)
            except Exception as error:  # noqa: BLE001 - raised where the pieces are read
                loop.call_soon_threadsafe(pieces.put_nowait, error)

        self._slots = self._slots or asyncio.Semaphore(4)
        async with self._slots:
            task = loop.run_in_executor(None, request)
            edge = 64  # samples of 16 kHz kept on both sides of a piece, so that the joins are not heard
            odd, held, begun, emitted = b"", np.zeros(edge, dtype=np.float32), False, 0
            kept = np.zeros(0, dtype=np.float32)
            while True:
                chunk = await pieces.get()
                if isinstance(chunk, Exception):
                    raise chunk
                last = chunk is None
                data = odd + (chunk or b"")
                odd = data[len(data) // 2 * 2 :]
                fresh = np.frombuffer(data[: len(data) // 2 * 2], "<i2").astype(np.float32) / 32768
                if not begun:  # Polly begins with about 0.1 s of quiet
                    loud = np.flatnonzero(np.abs(fresh) > 0.01)
                    if not len(loud) and not last:
                        continue
                    fresh, begun = fresh[max(0, (loud[0] if len(loud) else 0) - int(self.LEAD * 16_000)) :], True
                held = np.concatenate([held, fresh, np.zeros(edge, dtype=np.float32) if last else fresh[:0]])
                if len(held) < 4 * edge and not last:
                    continue
                ready = len(held) - edge  # up to here the samples after are known
                out = resample_poly(held, 3, 2).astype(np.float32)[edge * 3 // 2 : ready * 3 // 2]
                held = held[ready - edge :]
                # A piece is sent on once it is long enough to cover a late next one: the player has nothing else.
                kept = np.concatenate([kept, out])
                if len(kept) >= (0.2 if emitted else 0.35) * SAMPLE_RATE or (last and len(kept)):
                    emitted += len(kept)
                    yield kept
                    kept = kept[:0]
                if last:
                    break
            await task

    async def close(self) -> None:
        pass
