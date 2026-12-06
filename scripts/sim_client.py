"""Talks to the server with recorded speech, as the page would, and writes down what happened.

    python scripts/sim_client.py [--out talk.wav] [--persona TEXT] [--speaker N] STEP ...

A STEP is a WAV file (24 kHz mono) to say, a number of seconds to stay quiet, or
``wait``: stay quiet until the reply has been played to its end. The reply is
"played" in real time, pauses and clears included, and written with the user's
voice to a stereo file: user on the left, reply on the right.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import struct
import time
from collections import deque

import aiohttp
import numpy as np
import soundfile as sf

RATE, FRAME = 24_000, 480


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("steps", nargs="+")
    parser.add_argument("--url", default="http://127.0.0.1:8787/ws")
    parser.add_argument("--out")
    parser.add_argument("--persona", default="")
    parser.add_argument("--speaker", type=int, default=3)
    parser.add_argument("--no-backchannel", action="store_true")
    args = parser.parse_args()

    steps: deque = deque()
    for step in args.steps:
        if step == "wait":
            steps.append("wait")
        elif step.replace(".", "", 1).isdigit():
            steps.append(np.zeros(int(float(step) * RATE), dtype=np.float32))
        else:
            audio, rate = sf.read(step, dtype="float32", always_2d=True)
            assert rate == RATE, f"{step}: {rate} Hz"
            steps.append(audio[:, 0])

    queue: deque = deque()  # [id, text, pcm, position]
    state = {"paused": False, "frame": 0, "busy_until": 0.0, "replies": 0}
    left, right = [], []

    def log(text: str) -> None:
        print(f"{state['frame'] * FRAME / RATE:7.2f}  {text}", flush=True)

    async with aiohttp.ClientSession() as http, http.ws_connect(args.url) as ws:
        await ws.send_json(
            {"type": "start", "persona": args.persona, "speaker": args.speaker, "backchannel": not args.no_backchannel}
        )

        async def receive() -> None:
            async for message in ws:
                if message.type == aiohttp.WSMsgType.BINARY:
                    (length,) = struct.unpack_from("<I", message.data)
                    head = json.loads(message.data[4 : 4 + length])
                    pcm = np.frombuffer(message.data[4 + length :], dtype="<i2").astype(np.float32) / 32768
                    queue.append([head["id"], head["text"], pcm, 0])
                    state["replies"] += not head["aside"]
                    kind = "aside" if head["aside"] else head["model"]
                    log(f"audio  [{kind}] {head['text']}  ({len(pcm) / RATE:.2f} s)")
                elif message.type == aiohttp.WSMsgType.TEXT:
                    data = json.loads(message.data)
                    if data["type"] == "pause":
                        state["paused"] = True
                    elif data["type"] == "resume":
                        state["paused"] = False
                    elif data["type"] == "clear":
                        queue.clear()
                        state["paused"] = False
                    if data["type"] != "state":
                        log(json.dumps(data, ensure_ascii=False))

        receiver = asyncio.create_task(receive())
        started = time.monotonic()
        current, position, waited, quiet = None, 0, 0, 0
        while steps or current is not None:
            if current is None:
                current, position, waited, quiet = steps.popleft(), 0, 0, 0
                state["replies"] = 0
                if isinstance(current, str):
                    log("-- wait for the reply")
                elif current.any():
                    log(f"-- user speaks ({len(current) / RATE:.2f} s)")
            if isinstance(current, str):
                mic = np.zeros(FRAME, dtype=np.float32)
                waited += 1
                quiet = quiet + 1 if not queue and state["replies"] else 0
                if quiet >= 75 or waited >= 50 * 30:  # 1.5 s after the last sound; 30 s at most
                    current = None
            else:
                mic = current[position : position + FRAME]
                mic = np.pad(mic, (0, FRAME - len(mic)))
                position += FRAME
                if position >= len(current):
                    current = None
            await ws.send_bytes((mic * 32767).astype("<i2").tobytes())

            out = np.zeros(FRAME, dtype=np.float32)
            if queue and not state["paused"]:
                unit = queue[0]
                if unit[3] == 0:
                    log(f"plays  {unit[1]}")
                    await ws.send_json({"type": "played", "id": unit[0], "done": False})
                piece = unit[2][unit[3] : unit[3] + FRAME]
                out[: len(piece)] = piece
                unit[3] += FRAME
                if unit[3] >= len(unit[2]):
                    queue.popleft()
                    await ws.send_json({"type": "played", "id": unit[0], "done": True})
            left.append(mic)
            right.append(out)
            state["frame"] += 1
            await asyncio.sleep(max(0.0, started + state["frame"] * FRAME / RATE - time.monotonic()))
        receiver.cancel()

    if args.out:
        sf.write(args.out, np.stack([np.concatenate(left), np.concatenate(right)], axis=1), RATE)


if __name__ == "__main__":
    asyncio.run(main())
