"""What the machine under a Runtime is, and how fast VOICEVOX reads on it: asked through /invocations.

``{"op": "probe"}``: the processors and memory seen from here, and the time the running engine
takes for a few sentences. With ``"threads": N`` a second engine is started for the measurement
with that many threads, and stopped after: how many suit the machine is not known beforehand.
"""

from __future__ import annotations

import asyncio
import os
import time

import aiohttp

from .tts import Voicevox

PHRASES = ("曇り時々雨で、最高気温十四度", "最低気温十二度の予報なのだ", "傘を持っていくのがいいのだ！")
ENGINE = "/opt/voicevox_engine/run"


_one = asyncio.Lock()  # another engine is started on one port: one at a time


async def _read(engine: Voicevox, speaker: int) -> list[dict]:
    """The phrases read by ``engine``, asked as the conversation asks it (signed, where it is behind a Lambda URL);
    a refusal at either step is raised, not timed."""
    timings = []
    for text in PHRASES:
        began = time.monotonic()
        query = await engine.call("POST", "/audio_query", {"text": text, "speaker": speaker})
        asked = time.monotonic()
        wav = await engine.call("POST", "/synthesis", {"speaker": speaker}, query)
        timings.append({"query": round(asked - began, 2), "synthesis": round(time.monotonic() - asked, 2), "seconds_of_voice": round(len(wav) / 48000, 2)})
    return timings


async def run(asked: dict, tts: Voicevox | None) -> dict:
    """ValueError: what was asked cannot be measured here."""
    try:
        speaker = int(asked.get("speaker", 3))
        threads = None if asked.get("threads") is None else int(asked["threads"])
    except (TypeError, ValueError):
        raise ValueError("speaker and threads are numbers") from None
    if threads is not None and not 1 <= threads <= (os.cpu_count() or 1):
        raise ValueError(f"threads is between 1 and {os.cpu_count() or 1}, the processors here")
    if threads is None and tts is None:
        raise ValueError("no VOICEVOX is read with here: ask with threads, to start one")
    found: dict = {
        "cpu_count": os.cpu_count(),
        "usable": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "load": os.getloadavg(),
    }
    try:
        with open("/proc/meminfo") as memory:  # noqa: ASYNC230 - two lines of /proc, asked for once
            found["memory"] = memory.readline().split(":")[1].strip()
        with open("/proc/cpuinfo") as cpu:  # noqa: ASYNC230
            found["cpu"] = sorted({line.split(":")[1].strip() for line in cpu if line.startswith(("model name", "CPU part", "BogoMIPS"))})
    except OSError:
        pass
    if threads is None:
        assert tts is not None
        found["timings"] = await _read(tts, speaker)
        return found
    async with _one:
        found["threads"], found["timings"] = threads, await _another(threads, speaker)
    return found


async def _another(threads: int, speaker: int, port: int = 50031) -> list[dict]:
    """The phrases read by an engine started for it, with ``threads`` to work with."""
    process = await asyncio.create_subprocess_exec(
        "gosu",
        "user",
        ENGINE,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--cpu_num_threads",
        str(threads),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    engine = Voicevox(f"http://127.0.0.1:{port}")
    try:
        for _ in range(240):
            if process.returncode is not None:  # it is this one that is to answer, not another on the port
                raise RuntimeError(f"the engine ended as it started ({process.returncode})")
            try:
                await engine.version()
                break
            except (aiohttp.ClientError, TimeoutError):
                await asyncio.sleep(0.5)
        else:
            raise RuntimeError("the engine did not start")
        await _read(engine, speaker)  # the first reading loads the voice
        return await _read(engine, speaker)
    finally:
        await engine.close()
        if process.returncode is None:
            process.terminate()
        await process.wait()
