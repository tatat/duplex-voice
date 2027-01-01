"""Several pages in one Nova Sonic room, saying what they are told to, and what each of them got back.

    python scripts/room_client.py [--url ws://127.0.0.1:8787/ws] [--room ID] [--gate] [--voices | --opus] SCRIPT
    python scripts/room_client.py --runtime ARN --aws-profile PROFILE SCRIPT      # the app on AgentCore Runtime

With --runtime the pages go straight to the Runtime that takes SigV4 (``terraform output -raw runtime_arn``),
signed as the AWS profile, and the room's container is asked for the voices first, as the page does.

SCRIPT is a JSON list of steps, each one of:

    {"join": "名前"}                         a page comes into the room
    {"join": "名前", "call": true}           the sound of a call comes into it, as a page brings it in (after somebody's page)
    {"say": "名前", "text": "…"}             it says this (VOICEVOX makes the voice), and the step is over when it has
    {"quiet": 3.5}                           seconds in which nobody says anything
    {"wait": 20}                             until the voice has been quiet for 2 s (or this many seconds have gone)
    {"mute": "名前"} / {"unmute": "名前"}    the page mutes its microphone (tells the room, and sends none), or sends it again
    {"attach": "名前", "file": "PATH"}       the page attaches a file to the conversation (a server started with --files)
    {"write": "名前", "text": "…"}           the page writes this in the chat, for the voice to answer
    {"leave": "名前"}                        the page says goodbye

Every page sends its microphone in real time, silence between the steps; what each page is told is printed
with its name, and at the end how many seconds of voice each was sent. With --voices the pages ask for each
other's voices too, and how much of whose each got is said as well; with --opus they do as a browser that
can: their own microphones go as Opus packets, and the others' voices are taken so (counted, not unpacked).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import time
from pathlib import Path
from typing import Any

import aiohttp
import numpy as np
from yarl import URL

from duplex_voice import remote
from duplex_voice.room.opus import Packer

RATE, FRAME = 24_000, 480  # 20 ms frames, as the page's worklet sends them
VOICES = [8, 2, 13, 14]  # VOICEVOX speakers for the pages: not the room's own voice


class Page:
    def __init__(self, name: str, voice: int) -> None:
        self.name, self.voice = name, voice
        self.speech = np.zeros(0, dtype=np.int16)  # what is still to be said
        self.muted = False
        self.packer: Packer | None = None  # with --opus: its microphone goes packed
        self.voice_bytes = 0
        self.others: dict[int, list[float]] = {}  # whose voice (the number the room knows it by) -> [seconds, bytes, packets] of it
        self.last_other: dict[int, float] = {}  # and when it last came
        self.last_voice = 0.0
        self.ws: Any = None  # its socket, once it has come in
        self.tasks: list[asyncio.Task] = []
        self.started = asyncio.Event()
        self.doors: asyncio.Queue[dict] = asyncio.Queue()  # what the room answered to the files it offered


async def synthesize(http: aiohttp.ClientSession, engine: str, text: str, speaker: int) -> np.ndarray:
    async with http.post(f"{engine}/audio_query", params={"text": text, "speaker": speaker}, raise_for_status=True) as response:
        query = await response.json()
    query.update(outputSamplingRate=RATE, outputStereo=False)
    async with http.post(f"{engine}/synthesis", params={"speaker": speaker}, json=query, raise_for_status=True) as response:
        wav = await response.read()
    return np.frombuffer(wav[44:], dtype=np.int16)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("script")
    parser.add_argument("--url", default="ws://127.0.0.1:8787/ws")
    parser.add_argument("--engine", default="http://127.0.0.1:50021")
    parser.add_argument("--room", default=f"test{int(time.time()) % 100000}")
    parser.add_argument("--gate", action="store_true", help="begin as a meeting")
    parser.add_argument("--voices", action="store_true", help="the pages hear each other's voices, as well as the model's")
    parser.add_argument(
        "--opus", action="store_true", help="--voices, and Opus as a browser does it: the pages' microphones go packed, and the others' voices are taken so"
    )
    parser.add_argument("--runtime", metavar="ARN", help="the app on AgentCore Runtime (AWS_IAM), instead of --url")
    parser.add_argument("--aws-profile")
    parser.add_argument("--aws-region", default="ap-northeast-1")
    args = parser.parse_args()
    args.voices = args.voices or args.opus
    steps = json.loads(Path(args.script).read_text(encoding="utf-8"))  # noqa: ASYNC240 - before anything is going on
    began = time.monotonic()
    pages: dict[str, Page] = {}

    def log(name: str, text: str) -> None:
        print(f"{time.monotonic() - began:7.2f}  {name:>6}  {text}", flush=True)

    def got(page: Page) -> str:
        others = "".join(
            f", {seconds:.1f} s of {whose}'s" + (f" ({packets} packets, {size * 8 / seconds / 1000:.0f} kbps)" if packets else "")
            for whose, (seconds, size, packets) in sorted(page.others.items())
        )
        return f"got {page.voice_bytes / 48000:.1f} s of voice{others}"

    async def connect(http: aiohttp.ClientSession):
        if not args.runtime:
            return await http.ws_connect(f"{args.url}?room={args.room}")
        session = remote.room_session(args.room)
        url, headers = await asyncio.to_thread(remote.signed, args.runtime, args.aws_region, args.aws_profile, session)
        return await http.ws_connect(URL(url, encoded=True), headers=headers, max_msg_size=0, heartbeat=20)

    async with aiohttp.ClientSession() as http:
        if args.runtime:  # as the page does on opening: the room's container wakes meanwhile
            asked = time.monotonic()
            found = await asyncio.to_thread(
                remote.ask,
                args.runtime,
                args.aws_region,
                args.aws_profile,
                remote.room_session(args.room),
                {"op": "speakers", "room": args.room},
            )
            log("-", f"voices: {len(found.get('speakers', []))}, in {time.monotonic() - asked:.2f} s")

        async def receive(page: Page) -> None:
            # As a page's player would: the voice is played as it comes, one piece after another, and the room is
            # told when the first of a unit begins to be played and when the last of it has been. The player's own
            # clock stands still while it is held (pause).
            loop = asyncio.get_running_loop()
            until, unit, opening, held = 0.0, 0, False, 0.0
            due: list[list] = []  # [when by the player's clock, send, timer]: what is still to be said
            paused: float | None = None  # since when the player is held
            sent: set[asyncio.Future] = set()

            def clock() -> float:
                return (paused if paused is not None else time.monotonic()) - held

            def say(of: int, done: bool, at: float) -> None:
                entry: list = [at, None, None]

                def send() -> None:
                    due.remove(entry)
                    if page.ws.closed:
                        return
                    sending = asyncio.ensure_future(page.ws.send_json({"type": "played", "id": of, "done": done}))
                    sent.add(sending)  # kept until it is done
                    sending.add_done_callback(sent.discard)
                    sending.add_done_callback(lambda done: done.cancelled() or done.exception())  # closed meanwhile: nothing to say it to

                entry[1] = send
                if paused is None:
                    entry[2] = loop.call_later(max(0.0, at - clock()), send)
                due.append(entry)

            async for message in page.ws:
                if message.type == aiohttp.WSMsgType.BINARY:
                    whose = message.data[0] if args.voices else 0  # then every frame says first whose it is: 0, the model's
                    if whose:
                        if time.monotonic() - page.last_other.get(whose, 0.0) > 1.0:
                            log(page.name, f"hears {whose}")  # after a while of not hearing it
                        page.last_other[whose] = time.monotonic()
                        got = page.others.setdefault(whose, [0.0, 0, 0])
                        packed = message.data[1] == 1  # then how it is sent: samples, or an Opus packet of 20 ms
                        got[0] += 0.02 if packed else (len(message.data) - 2) / 48000
                        got[1] += len(message.data) - 2
                        got[2] += packed
                        continue
                    page.voice_bytes += len(message.data) - (1 if args.voices else 0)
                    page.last_voice = time.monotonic()
                    if unit and opening:
                        say(unit, False, max(until, clock()))
                        opening = False
                    until = max(until, clock()) + (len(message.data) - (1 if args.voices else 0)) / 48000
                    continue
                event = json.loads(message.data)
                kind = event.get("type")
                if kind == "voice.unit":
                    if event.get("end"):
                        say(event["id"], True, until)
                        unit = 0 if unit == event["id"] else unit
                    else:
                        unit, opening = event["id"], event["id"] != 0
                elif kind == "clear":
                    if paused is not None:
                        held, paused = held + time.monotonic() - paused, None
                    until, unit = 0.0, 0
                    for entry in due:
                        if entry[2]:
                            entry[2].cancel()
                    due.clear()
                elif kind == "pause" and paused is None:
                    paused = time.monotonic()
                    for entry in due:
                        if entry[2]:
                            entry[2].cancel()
                elif kind == "resume" and paused is not None:
                    held, paused = held + time.monotonic() - paused, None
                    for entry in due:
                        entry[2] = loop.call_later(max(0.0, entry[0] - clock()), entry[1])
                if kind == "session.started":
                    page.started.set()
                    log(page.name, f"started in room {event.get('room')} as {event.get('name')}")
                elif kind == "session.input_transcript.delta":
                    log(page.name, f"heard (sonic)   {event.get('name', '-')}: {event['delta']}")
                elif kind == "session.input_transcript.other":
                    log(page.name, f"heard (transcribe) {event.get('name', '-')}: {event['text']}")
                elif kind == "session.output_transcript.delta":
                    log(page.name, f"said            {event['delta']}")
                elif kind == "room.members":
                    log(page.name, f"members {event['members']}  floor {event['floor']}  muted {event.get('muted')}  many {event['many']}")
                elif kind == "room.history":
                    log(page.name, f"history of {len(event['turns'])} turns: {event['turns']}")
                elif kind == "stage.events":
                    log(page.name, f"page            {event['page']['url']}  {len(event['events'])} events so far")
                elif kind == "stage.event":
                    log(page.name, f"creature        {event['event']}")
                elif kind in ("file.upload", "file.refused"):
                    page.doors.put_nowait(event)
                elif kind == "attachment":
                    log(page.name, f"attachment      {event['file']}")
                elif kind == "chat.note":
                    log(page.name, f"written in the chat:\n{event['text']}")
                elif kind in ("activity", "error", "session.closed", "clear", "opus", "room.summary"):
                    log(page.name, f"{kind} {event.get('text') or event.get('error') or event.get('usage') or ''}")

        async def microphone(page: Page) -> None:
            await page.started.wait()
            tick = time.monotonic()
            while not page.ws.closed:
                frame = page.speech[:FRAME]
                page.speech = page.speech[FRAME:]
                if len(frame) < FRAME:
                    frame = np.concatenate([frame, np.zeros(FRAME - len(frame), dtype=np.int16)])
                if not page.muted:
                    for sound in page.packer.pack(frame.tobytes()) if page.packer else [frame.tobytes()]:
                        await page.ws.send_bytes(sound)
                tick += FRAME / RATE
                await asyncio.sleep(max(0.0, tick - time.monotonic()))

        for step in steps:
            if "join" in step:
                page = pages[step["join"]] = Page(step["join"], VOICES[len(pages) % len(VOICES)])
                page.ws = await connect(http)
                start = {"type": "start", "voice": "3", "room": args.room, "name": page.name, "gate": args.gate}
                if step.get("call"):
                    start = {"type": "start", "room": args.room, "call": True}
                elif args.voices:
                    start["voices"] = "opus" if args.opus else True
                if args.opus:
                    start["opus"], page.packer = True, Packer()
                await page.ws.send_json(start)
                page.tasks = [asyncio.ensure_future(receive(page)), asyncio.ensure_future(microphone(page))]
                await asyncio.wait_for(page.started.wait(), 120)  # a Runtime may have to start first
            elif "say" in step:
                page = pages[step["say"]]
                page.speech = await synthesize(http, args.engine, step["text"], page.voice)
                log(page.name, f"says {step['text']}  ({len(page.speech) / RATE:.1f} s)")
                while len(page.speech):
                    if any(task.done() for task in page.tasks):  # nobody is left to send it
                        raise SystemExit(f"{page.name}: the connection closed while it was speaking")
                    await asyncio.sleep(0.05)
            elif "quiet" in step:
                await asyncio.sleep(step["quiet"])
            elif "wait" in step:
                waiting = time.monotonic()
                limit = waiting + step["wait"]
                while time.monotonic() < limit:  # until some voice has come, and then 2 s of none
                    last = max((p.last_voice for p in pages.values()), default=0.0)
                    if last > waiting and time.monotonic() - last > 2.0:
                        break
                    await asyncio.sleep(0.2)
            elif "mute" in step or "unmute" in step:
                page = pages[step.get("mute") or step["unmute"]]
                page.muted = "mute" in step
                await page.ws.send_json({"type": "session.mute", "on": page.muted})
                log(page.name, "mutes" if page.muted else "unmutes")
            elif "write" in step:
                await pages[step["write"]].ws.send_json({"type": "chat.text", "text": step["text"]})
                log(step["write"], f"writes {step['text']}")
            elif "attach" in step:
                page, path = pages[step["attach"]], Path(step["file"])
                data = path.read_bytes()  # noqa: ASYNC240 - a file of the script's own
                await page.ws.send_json({"type": "file.offer", "ref": 1, "name": path.name, "mime": "", "size": len(data)})
                door = await asyncio.wait_for(page.doors.get(), 10)
                if door["type"] == "file.refused":
                    log(page.name, f"not attached: {door['message']}")
                    continue
                form = aiohttp.FormData(door["fields"])
                form.add_field("file", data, filename=path.name)
                # Where the room says, which may be beside the room's own address.
                async with http.post(
                    URL(args.url.replace("ws", "http", 1)).join(URL(f"/{door['url']}")) if "://" not in door["url"] else door["url"], data=form
                ) as sent:
                    log(page.name, f"sent {path.name} ({len(data)} bytes): {sent.status}")
                await page.ws.send_json({"type": "file.sent", "ref": 1, "id": door["id"]})
            elif "leave" in step:
                page = pages.pop(step["leave"])
                await page.ws.send_json({"type": "session.close"})
                await asyncio.sleep(1.0)
                await page.ws.close()
                for task in page.tasks:
                    task.cancel()
                log(page.name, f"left; {got(page)}")
        await asyncio.sleep(1)
        for page in pages.values():
            log(page.name, got(page))
            with contextlib.suppress(ConnectionError):  # a call goes with the last of the people, and is gone by now
                await page.ws.send_json({"type": "session.close"})
        await asyncio.sleep(2)
        for page in pages.values():
            await page.ws.close()
            for task in page.tasks:
                task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
