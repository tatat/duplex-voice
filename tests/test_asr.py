"""The Whisper child, as the conversations share it: a request given up, a child that stops answering, one that has ended."""

from __future__ import annotations

import asyncio
import sys

import numpy as np
import pytest

from duplex_voice.asr import Transcriber

# Stands in for asr_worker: answers each request with its number; what the file named says is done on the next one
# ("slow": answered after a while; "hang": never; "die": the child ends).
CHILD = """
import json, sys, time
out, inp, mood = sys.stdout.buffer, sys.stdin.buffer, sys.argv[1]
out.write(b'{"ready": true}\\n'); out.flush()
n = 0
while True:
    line = inp.readline()
    if not line:
        break
    inp.read(4 * json.loads(line)["samples"])
    how = open(mood).read().strip()
    open(mood, "w").close()
    if how == "die":
        sys.exit(1)
    if how == "hang":
        time.sleep(3600)
    if how == "slow":
        time.sleep(0.3)
    n += 1
    out.write(json.dumps({"text": str(n), "no_speech": 0.0, "seconds": 0.0}).encode() + b"\\n"); out.flush()
"""
AUDIO = np.zeros(1600, dtype=np.float32)


@pytest.fixture
def child(tmp_path):
    mood = tmp_path / "mood"
    mood.write_text("")
    made = Transcriber(sample_rate=16_000, command=[sys.executable, "-c", CHILD, str(mood)])  # its first request: 1
    yield made, mood
    made.close()


def test_a_request_given_up_in_its_turn_does_not_give_its_answer_to_the_next(child):
    made, mood = child

    async def scene() -> None:
        mood.write_text("slow")
        first = asyncio.ensure_future(made(AUDIO))
        waiting = asyncio.ensure_future(made(AUDIO))  # behind the first: given up before its turn, it is never sent
        last = asyncio.ensure_future(made(AUDIO))
        await asyncio.sleep(0.1)
        first.cancel()
        waiting.cancel()
        assert (await last)["text"] == "3"  # 2 was the first one's, thrown away; nothing was sent for the one that waited
        assert (await made(AUDIO))["text"] == "4"

    asyncio.run(scene())


def test_a_child_that_does_not_answer_is_put_away_and_another_started(child, monkeypatch):
    made, mood = child

    async def scene() -> None:
        monkeypatch.setattr(Transcriber, "DEADLINE", 0.3)
        mood.write_text("hang")
        stuck = made._process
        with pytest.raises(RuntimeError, match="did not answer"):
            await made(AUDIO)
        assert stuck.poll() is not None  # reaped
        monkeypatch.setattr(Transcriber, "DEADLINE", 30.0)
        assert (await made(AUDIO))["text"] == "2"  # another child: its own first request was 1

    asyncio.run(scene())


def test_a_child_that_has_ended_is_followed_by_another(child):
    made, mood = child

    async def scene() -> None:
        mood.write_text("die")
        with pytest.raises(RuntimeError, match="stopped"):
            await made(AUDIO)
        assert (await made(AUDIO))["text"] == "2"

    asyncio.run(scene())
