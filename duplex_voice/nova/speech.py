"""What is said that the model did not just say: the words to wait by, recorded beforehand, and what it writes cut up for another voice."""

from __future__ import annotations

import asyncio
import base64
import re

import numpy as np

from ..stretch import Stretch
from . import wire

HOLDS = ("ちょっと待ってね", "ちょっと調べてみるね", "えっとね、ちょっと待って", "うーんと、ちょっと考えるね", "少し待ってね")
HOLDS_NODA = ("ちょっと待つのだ", "ちょっと調べてみるのだ", "えっと、ちょっと待ってほしいのだ", "うーんと、ちょっと考えるのだ", "少し待ってほしいのだ")
HOLD: dict = {}  # a voice -> the holding words, said by it: [(words, PCM)]
MAKING: list = []  # the tasks that make them


def holding(args, tts, persona: str, voice: str, speaker: int) -> object:
    """Has the holding words made in the voice of a conversation, once: ``tts``'s ``speaker``, or without one the
    model's own ``voice``. Returns what they are kept under in ``HOLD``: the voice, and with ``tts`` the words too."""
    phrases = HOLDS_NODA if "のだ" in persona else HOLDS
    key = ("voicevox", speaker, phrases) if tts else voice
    if key not in HOLD:
        HOLD[key] = []
        # Kept: a task nobody holds may be thrown away before it is done.
        MAKING.append(asyncio.ensure_future(synthesize(tts, speaker, phrases, HOLD[key]) if tts else record(args, voice)))
    return key


async def synthesize(tts, speaker: int, phrases: tuple[str, ...], into: list) -> None:
    """The holding words in the other voice."""
    for phrase in phrases:
        try:
            into.append((phrase, pcm16(await tts.synthesize(phrase, speaker))))
        except Exception as error:  # noqa: BLE001 - there will be no holding word, that is all
            print(f"holding word not made ({phrase}): {error!r}", flush=True)
    print(f"holding words: {len(into)} of {len(phrases)} made", flush=True)


def pcm16(samples: np.ndarray) -> bytes:
    return (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()


_ASCII = re.compile(r"(?<=[!-~]) (?=[!-~])")  # a space inside English, which stays


def pieces(text: str) -> list[str]:
    """What the model wrote, cut for reading out.

    It writes for its own voice: no commas or full stops, a space where it would
    breathe. The spaces become commas, and the text is cut after a sentence, or
    after a phrase once there is enough of it, so that the first piece is short.
    """
    text = _ASCII.sub("\u00a0", re.sub(r"\s+", " ", text).strip()).replace(" ", "、").replace("\u00a0", " ")
    pieces, piece = [], ""
    for part in re.findall(r"[^、。！？!?]+[、。！？!?]*", text):
        piece += part
        if part[-1] in "。！？!?" or len(piece) >= 14:
            pieces.append(piece.rstrip("、"))
            piece = ""
    if piece.strip("、"):
        pieces.append(piece.rstrip("、"))
    return [p for p in pieces if p]


async def record(args, voice: str) -> None:
    """Have the voice say each holding word once, and keep the recordings."""

    async def one(phrase: str) -> None:
        try:
            pcm = await asyncio.wait_for(say(args, voice, phrase), 20)
        except Exception as error:  # noqa: BLE001 - there will be no holding word, that is all
            print(f"holding word not recorded ({phrase}): {error}", flush=True)
            return
        if len(pcm) > 9600:
            HOLD[voice].append((phrase, pcm))

    await asyncio.gather(*(one(phrase) for phrase in HOLDS))


async def say(args, voice: str, phrase: str) -> bytes:
    """One short session in which the model is asked, in writing, to say ``phrase`` and nothing else."""
    link = await wire.open(args.aws_region, args.aws_profile)
    try:
        await link.send(
            {"sessionStart": {"inferenceConfiguration": {"maxTokens": 200, "topP": 0.9, "temperature": 0.3}}},
            {"promptStart": {"promptName": wire.PROMPT, "textOutputConfiguration": wire.PLAIN, "audioOutputConfiguration": {**wire.AUDIO, "voiceId": voice}}},
            *wire.text("system", "SYSTEM", "相手が書いた言葉を、そのまま、くだけた明るい調子で声に出す。ほかのことは言わない。"),
            wire.microphone(),
            *wire.text("line", "USER", phrase, interactive=True),
        )
    except BaseException:
        await link.close()
        raise

    async def quiet() -> None:  # the model answers only while a microphone is being heard
        while True:
            await link.send(wire.audio(bytes(1536)))
            await asyncio.sleep(0.032)

    listening = asyncio.ensure_future(quiet())
    pcm = bytearray()
    try:
        async for kind, body in link.events():
            if kind == "audioOutput":
                pcm += base64.b64decode(body["content"])
            elif kind == "contentEnd" and body.get("type") == "AUDIO":
                break
    finally:
        listening.cancel()
        await asyncio.gather(listening, return_exceptions=True)
        await link.close()
    return bytes(pcm)


def paced(pcm: bytes, speed: float | None) -> bytes:
    if not speed or speed <= 1.01:
        return pcm
    faster = Stretch(speed)
    return faster.feed(pcm) + faster.flush()
