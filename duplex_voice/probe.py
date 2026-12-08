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

PHRASES = ("曇り時々雨で、最高気温十四度", "最低気温十二度の予報なのだ", "傘を持っていくのがいいのだ！")
ENGINE = "/opt/voicevox_engine/run"


async def _read(url: str, speaker: int) -> list[dict]:
    timings = []
    async with aiohttp.ClientSession() as http:
        for text in PHRASES:
            began = time.monotonic()
            async with http.post(f"{url}/audio_query", params={"text": text, "speaker": speaker}) as response:
                query = await response.json()
            asked = time.monotonic()
            async with http.post(f"{url}/synthesis", params={"speaker": speaker}, json=query) as response:
                wav = await response.read()
            timings.append({"query": round(asked - began, 2), "synthesis": round(time.monotonic() - asked, 2), "seconds_of_voice": round(len(wav) / 48000, 2)})
    return timings


async def run(asked: dict, url: str) -> dict:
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
    threads = asked.get("threads")
    if threads is None:
        found["timings"] = await _read(url, int(asked.get("speaker", 3)))
        return found
    port = 50031
    engine = await asyncio.create_subprocess_exec(
        "gosu",
        "user",
        ENGINE,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--cpu_num_threads",
        str(int(threads)),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        other = f"http://127.0.0.1:{port}"
        async with aiohttp.ClientSession() as http:
            for _ in range(240):
                try:
                    async with http.get(f"{other}/version"):
                        break
                except aiohttp.ClientError:
                    await asyncio.sleep(0.5)
        await _read(other, int(asked.get("speaker", 3)))  # the first reading loads the voice
        found["threads"], found["timings"] = int(threads), await _read(other, int(asked.get("speaker", 3)))
    finally:
        engine.terminate()
        await engine.wait()
    return found
