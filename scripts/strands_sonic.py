"""Nova Sonic through Strands' BidiAgent, given speech as a microphone would give it: what comes out, and when.

For trying whether the voice model could be moved onto Strands (docs/strands-sonic.md). It does not run in this
project's environment: Strands' bidirectional models want an older AWS SDK than the project has, so it is run in
one of its own, on a Mac (the voices are made by ``say``):

    AWS_PROFILE=PROFILE uv run --no-project --python 3.14 --with 'strands-agents[bidi]==1.69.0' python scripts/strands_sonic.py talk
        [--restart SECONDS] [--barge] [--long] [--tool SECONDS] [--gap SECONDS] [--endpointing HIGH|MEDIUM|LOW]
    AWS_PROFILE=PROFILE uv run --no-project ... python scripts/strands_sonic.py spare [--idle SECONDS] [--speed N] [--silence]

(1.69.0 is what it was tried with; without the ``==1.69.0``, whatever is newest.)

talk: a question only the tool can answer (a shop that does not exist), and then one about what was said before. --restart: the connection is renewed
after so many seconds (20 falls in the middle of the second question); --barge: something is said over the answer
(with --long, so that there is an answer to speak over).
spare: a connection opened with a history, left alone, and then given an utterance from a tape faster than it was spoken.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import boto3
from strands import tool
from strands.bidi import BidiAgent
from strands.bidi.models.bedrock import BedrockNovaSonicModel
from strands.bidi.types.media import AudioDelta

MODEL = "amazon.nova-2-5-sonic"
RATE = 24_000
FRAME = RATE // 50 * 2  # bytes in 20 ms of 16-bit samples
QUIET = ("BidiAudioDeltaEvent", "BidiUsageEvent", "BidiTranscriptStartEvent", "BidiTranscriptStopEvent", "BidiAudioStartEvent", "ToolResultMessageEvent")

# What only the tool knows: an answer with it in it came from the tool, and not from what the model knows.
FACT = "たぬき堂という和菓子屋。創業は1912年。"

_began = time.monotonic()
_wait = 3.0  # seconds the tool takes


def log(*said: Any) -> None:
    print(f"{time.monotonic() - _began:6.2f}", *said, flush=True)


def voice(text: str) -> bytes:
    """``text`` spoken, as 16-bit samples at RATE."""
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "voice.wav"
        subprocess.run(["say", "-v", "Kyoko", "-o", str(out), f"--data-format=LEI16@{RATE}", text], check=True)
        data = out.read_bytes()
    return data[data.index(b"data") + 8 :]


def quiet(seconds: float) -> bytes:
    return bytes(int(seconds * 50) * FRAME)


@tool
async def ask_expert(question: str) -> str:
    """知識や調べものの質問を裏の係に聞く。

    Args:
        question: 聞きたいこと。
    """
    log("  TOOL called:", question)
    await asyncio.sleep(_wait)
    log("  TOOL answers")
    return FACT


async def give(agent: BidiAgent, sound: bytes, speed: float = 1.0) -> None:
    """``sound`` to the agent a frame at a time, at the speed it was spoken (or ``speed`` times that)."""
    began = time.monotonic()
    for n, at in enumerate(range(0, len(sound), FRAME)):
        await agent.send(AudioDelta(format="pcm", source={"bytes": sound[at : at + FRAME]}))
        await asyncio.sleep(max(0.0, began + (n + 1) * 0.02 / speed - time.monotonic()))


async def listen(agent: BidiAgent) -> None:
    """What the agent gives out, a line for each event but the sound itself (said once, as it begins)."""
    sounding = False
    async for event in agent.receive():
        name = type(event).__name__
        if name == "BidiAudioDeltaEvent" and not sounding:
            sounding = True
            log("  audio begins")
        if name in ("BidiAudioStopEvent", "BidiResponseStopEvent"):
            sounding = False
        if name not in QUIET:
            shown = {key: value for key, value in dict(event).items() if key != "type"}
            log(f"  {name} {json.dumps(shown, ensure_ascii=False, default=str)[:230]}")


async def run(agent: BidiAgent, speak: Callable[[], Awaitable[None]]) -> None:
    """The agent started, ``speak`` at its microphone, and what it gives out logged, until all is said.

    If listening fails the trial ends there, with what it failed of: the microphone is not left speaking to an agent
    that takes no more (after a restart that failed, sending waits for ever)."""
    await agent.start()
    log("started")
    listening, speaking = asyncio.ensure_future(listen(agent)), asyncio.ensure_future(speak())
    try:
        await asyncio.wait({listening, speaking}, return_when=asyncio.FIRST_COMPLETED)
        if listening.done():
            raise listening.exception() or RuntimeError("the agent gave out no more, before all was said")
        speaking.result()
    finally:
        for task in (listening, speaking):
            task.cancel()
        await asyncio.gather(listening, speaking, return_exceptions=True)
        await agent.stop()
        log("stopped")


def sonic(connection: dict[str, Any] | None = None, endpointing: str = "") -> BedrockNovaSonicModel:
    audio: Any = {"input": {"sample_rate": RATE}, "output": {"sample_rate": RATE}}
    model: Any = {"model_id": MODEL, "connection": connection or {}}
    if endpointing:  # how soon a pause is taken for the end of a turn: goes into the session's start as it is
        model["params"] = {"turnDetectionConfiguration": {"endpointingSensitivity": endpointing}}
    return BedrockNovaSonicModel(boto_session=boto3.Session(region_name="ap-northeast-1"), voice="tiffany", audio=audio, **model)


async def talk(args: argparse.Namespace) -> None:
    global _wait
    _wait = args.tool
    questions = [
        voice("こんにちは。みどり川商店街でいちばん古いお店は何ですか。"),
        voice("ありがとう。じゃあ、さっきわたしが聞いたお店の名前をもう一度言って。"),
    ]
    over = voice("ちょっと待って。")
    length = "答えるときは、関連する話も交えて六文以上で長く話します。" if args.long else "短く話します。"
    agent = BidiAgent(
        model=sonic({"restart_after_s": args.restart} if args.restart else None, args.endpointing),
        tools=[ask_expert],
        system_prompt=f"あなたは気さくな話し相手です。{length}知識の質問は自分で答えず、必ず ask_expert に聞いて、その答えを伝えます。",
    )

    async def speak() -> None:
        await give(agent, quiet(1))
        log("SAY the first question")
        await give(agent, questions[0])
        await give(agent, quiet(args.gap))
        if args.barge:
            log("SAY something over the answer")
            await give(agent, over)
            await give(agent, quiet(6))
        log("SAY the second question")
        await give(agent, questions[1])
        await give(agent, quiet(14))
        kept = [
            {message["role"]: [f"{next(iter(block))}: {str(next(iter(block.values())))[:50]}" for block in message["content"]]} for message in agent.messages
        ]
        log("messages kept:", json.dumps(kept, ensure_ascii=False))

    await run(agent, speak)


async def spare(args: argparse.Namespace) -> None:
    question = voice("ねえ、わたしの好きな果物は何だったっけ。")
    history: Any = [
        {"role": "user", "content": [{"text": "A: わたしの好きな果物はりんごです。"}]},
        {"role": "assistant", "content": [{"text": "りんご、いいね。"}]},
    ]
    agent = BidiAgent(model=sonic(), system_prompt="あなたは気さくな話し相手です。短く話します。", messages=history)

    async def speak() -> None:
        log("it has a history of 2")
        if args.silence:
            await give(agent, quiet(args.idle))
        else:
            await asyncio.sleep(args.idle)
        log(f"left alone for {args.idle} s ({'silence sent' if args.silence else 'nothing sent'}); now the tape, {args.speed} times as fast")
        await give(agent, quiet(0.5) + question, args.speed)
        log("tape given")
        await give(agent, quiet(8))

    await run(agent, speak)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ways = parser.add_subparsers(dest="way", required=True)
    talking = ways.add_parser("talk")
    talking.add_argument("--restart", type=int, default=0, metavar="SECONDS", help="renew the connection after so long (default: Strands' own, 7 minutes)")
    talking.add_argument("--barge", action="store_true", help="say something over the first answer")
    talking.add_argument("--long", action="store_true", help="ask for long answers")
    talking.add_argument("--tool", type=float, default=3.0, metavar="SECONDS", help="how long the tool takes")
    talking.add_argument("--endpointing", default="", choices=("", "HIGH", "MEDIUM", "LOW"), help="how soon a pause ends a turn (default: the model's own)")
    talking.add_argument("--gap", type=float, default=14.0, metavar="SECONDS", help="quiet after the first question")
    sparing = ways.add_parser("spare")
    sparing.add_argument("--idle", type=float, default=30.0, metavar="SECONDS")
    sparing.add_argument("--speed", type=float, default=5.0)
    sparing.add_argument("--silence", action="store_true", help="send silence while it is left alone, and not nothing")
    args = parser.parse_args()
    asyncio.run(talk(args) if args.way == "talk" else spare(args))


if __name__ == "__main__":
    main()
