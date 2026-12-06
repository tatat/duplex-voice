"""Recognizes the same utterances with Whisper and with Amazon Transcribe (streaming), side by side.

    AWS_PROFILE=PROFILE python scripts/compare_transcribe.py [--region ap-northeast-1] WAV_OR_DIRECTORY ...

Each WAV is sent to Transcribe at the speed it was spoken, followed by quiet, so
the times are those a conversation would see: "first" is when the first partial
result arrived after the voice began, "settled" is when the text stopped changing
after the voice ended, "final" is when Transcribe marked it final.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import time
from pathlib import Path

import numpy as np
import soundfile as sf
from amazon_transcribe.auth import StaticCredentialResolver
from amazon_transcribe.client import TranscribeStreamingClient
from scipy.signal import resample_poly

from duplex_voice.asr import Transcriber

RATE = 16_000


def load(path: Path) -> np.ndarray:
    audio, rate = sf.read(path, dtype="float32", always_2d=True)
    g = int(np.gcd(RATE, rate))
    return resample_poly(audio[:, 0], RATE // g, rate // g).astype(np.float32)


def voice_span(audio: np.ndarray) -> tuple[float, float]:
    """Seconds at which the voice begins and ends."""
    frames = audio[: len(audio) // 320 * 320].reshape(-1, 320)
    loud = np.flatnonzero(np.sqrt((frames**2).mean(axis=1)) > 0.01)
    return (loud[0] * 0.02, (loud[-1] + 1) * 0.02) if len(loud) else (0.0, len(audio) / RATE)


async def transcribe(client: TranscribeStreamingClient, audio: np.ndarray, language: str) -> dict:
    stream = await client.start_stream_transcription(
        language_code=language, media_sample_rate_hz=RATE, media_encoding="pcm"
    )
    begin, end = voice_span(audio)
    pcm = (np.clip(np.concatenate([audio, np.zeros(2 * RATE, dtype=np.float32)]), -1, 1) * 32767).astype("<i2")
    started = time.monotonic()

    async def send() -> None:
        for n, at in enumerate(range(0, len(pcm), 1600)):  # 100 ms at a time
            await stream.input_stream.send_audio_event(audio_chunk=pcm[at : at + 1600].tobytes())
            await asyncio.sleep(max(0.0, started + (n + 1) * 0.1 - time.monotonic()))
        await stream.input_stream.end_stream()

    sender = asyncio.create_task(send())
    done, current, first, changed, final = [], "", None, None, None
    async for event in stream.output_stream:
        now = time.monotonic() - started
        for result in event.transcript.results:
            text = result.alternatives[0].transcript if result.alternatives else ""
            if text and first is None:
                first = now
            if "".join(done) + text != "".join(done) + current:
                changed = now
            current = text
            if not result.is_partial:
                done.append(text)
                current, final = "", now
    await sender
    return {
        "text": "".join(done) + current,
        "first": None if first is None else first - begin,
        "settled": None if changed is None else changed - end,
        "final": None if final is None else final - end,
    }


def credentials() -> StaticCredentialResolver:
    """Whatever the AWS CLI would use (AWS_PROFILE included): it knows more sign-in kinds than the library."""
    exported = json.loads(
        subprocess.run(
            ["aws", "configure", "export-credentials", "--format", "process"], check=True, capture_output=True
        ).stdout
    )
    return StaticCredentialResolver(
        exported["AccessKeyId"], exported["SecretAccessKey"], exported.get("SessionToken")
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--region", default="ap-northeast-1")
    parser.add_argument("--language", default="ja-JP")
    args = parser.parse_args()
    files = sorted(f for p in args.paths for f in ([p] if p.is_file() else p.glob("*.wav")))

    whisper = Transcriber(sample_rate=RATE)
    client = TranscribeStreamingClient(region=args.region, credential_resolver=credentials())
    fmt = lambda value: "  -  " if value is None else f"{value:5.2f}"  # noqa: E731
    try:
        for file in files:
            audio = load(file)
            local = await whisper(audio, args.language[:2])
            cloud = await transcribe(client, audio, args.language)
            print(f"{file.name}  ({len(audio) / RATE:.1f} s)")
            print(f"  Whisper     {local['text']}   [{local['seconds']:.2f} s]")
            print(
                f"  Transcribe  {cloud['text']}   "
                f"[first {fmt(cloud['first'])}  settled {fmt(cloud['settled'])}  final {fmt(cloud['final'])}]"
            )
    finally:
        whisper.close()


if __name__ == "__main__":
    asyncio.run(main())
