"""A room's conversation with the model, from its first page coming in to its last going out."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import random
import re
import time
import uuid
from collections import deque
from collections.abc import Coroutine
from typing import Any

import aiohttp
import numpy as np

from .. import character, expert, llm, voice
from ..recognizers import TranscribeSession
from ..stretch import Stretch
from . import prompts, speech, transcript, wire
from .asides import Asides, is_loud
from .memory import Memory
from .opus import Unpacker
from .rooms import OPUS, ROOMS, Participant, Room
from .watcher import unasked

DATA = re.compile(r"\s*[\[{]\s*[\[{\"]")  # the beginning of JSON, which nobody says

RENEW = 6.5 * 60  # seconds after which a stream is replaced: the model ends one at 8 minutes
DIGEST, KEEP = 40, 20  # with more turns than DIGEST not yet summarized, all but the last KEEP are
RECENT = 10  # turns a page coming into a room is shown word for word; what came before, it is given as a summary

FRAME = 24000  # bytes of the voice in one message to the page: half a second

GRACE = 20.0  # seconds a room is kept after its last page went away without saying goodbye, for it to come back
CARRIED = 20.0  # seconds an answer brought to a new stream waits for that stream to ask for it
# What has happened to the creature, as the voice is told it: so many lines at most, none older than so many seconds.
JOURNAL = 8
FRESH = 180.0
LATE = 1.0  # seconds after an utterance is taken to be over in which what the model heard of it may still be written
RELEASE = 1.5  # seconds of quiet after which, with several in a room and no meeting, whoever was speaking lets go of the model
TRAIL = 0.6  # seconds of quiet after which one's microphone is no longer passed on to the others: its voice, and not its silence


class Session:
    """A room's conversation with the model: what the pages send up, what the model sends down, and what is kept between."""

    def __init__(self, room: Room, asked: dict, args, tts) -> None:
        self.room, self.asked, self.args, self.tts = room, asked, args, tts
        # With another voice (VOICEVOX) the model's own is thrown away, and what it writes is read out instead.
        self.voice: str
        self.clips_of: object  # what the holding words are kept under: the voice, and with VOICEVOX the words too
        if self.tts:
            self.voice, self.speaker = wire.VOICES[0][0], int(self.asked["voice"]) if str(self.asked.get("voice", "")).isdigit() else 3
            self.persona = (self.asked.get("persona") or "").strip() or self.args.persona or llm.DEFAULT_PERSONA
            self.holds = speech.HOLDS_NODA if "のだ" in self.persona else speech.HOLDS
            self.clips_of = ("voicevox", self.speaker, self.holds)
        else:
            self.voice, self.speaker = str(self.asked["voice"]) if self.asked.get("voice") in dict(wire.VOICES) else wire.VOICES[0][0], 0
            self.persona = (self.asked.get("persona") or "").strip() or self.args.persona or voice.PERSONA
            self.clips_of = self.voice
        # The names the model answers to in a meeting. Whether this is one is for whoever knows how many are in the
        # room: the page says so when the conversation starts, and may say otherwise at any time during it. (The
        # first time a second page comes in it is made one, where it was not: see ``admit``.)
        self.callable_by = (
            [transcript.plain(name) for name in (self.args.sonic_gate or "").split(",") if transcript.plain(name)] if self.args.sonic_transcribe else []
        )
        gated = self.asked.get("gate") if isinstance(self.asked.get("gate"), bool) else self.args.sonic_gate_start == "on"
        self.names = list(self.callable_by) if gated else []  # empty: everything said is for the model
        # The room's, not a page's: whoever comes in later is told how it is, whatever its own page had chosen.
        self.room.gate = bool(self.names) if self.callable_by else None

        self.members = self.room.members
        self.people: dict[str, Participant] = {}  # everyone who has been in the room, by id: their turns are closed on their own clocks
        self.floor: dict = {"p": None, "was": None}  # whose microphone the model hears now, and last
        self.asides = [Asides(kept=self.args.sonic_asides == "keep")]  # of whoever has the floor

        # The transcript, for Opus and for the next stream; and what is kept of its older turns in fewer words.
        self.log = transcript.Transcript(lambda who: self.people[who].at() if who in self.people else 0.0, transcript.seeded())
        self.turns = self.log.turns
        digest_over, keep = (int(n) for n in os.environ.get("DUPLEX_SONIC_DIGEST", f"{DIGEST},{KEEP}").split(","))
        self.memory = Memory(self.log, lambda: self.room.many, self.tell, digest_over, keep)

        # Where the creature is, the same on every page in the room; and what has happened to it lately, for the
        # voice to be told when it looks around (seen).
        self.avatar = character.Body(self.room.send_json, self.happened)
        self.journal: deque[tuple[float, str]] = deque(maxlen=JOURNAL)
        # Who moves it: Haiku on what the voice says (Director), the voice itself through its tool (--sonic-body
        # sonic), or both: what the voice names in a turn is the voice's, and Haiku adds what it left unnamed.
        self.director = character.Director(self.directed) if self.args.sonic_body in ("haiku", "both") else None

        # The model has no dial for how fast it speaks, and does not speed up when asked: its voice is shortened here.
        self.faster = Stretch(self.args.speed) if self.args.speed and self.args.speed > 1.01 and not self.tts else None
        self.state: dict[str, Any] = {
            "heard": 0,
            "speaking": False,
            "opus": False,
            "mute": False,
            "until": 0.0,
            "cut": 0,
            "hearing": False,
            "asking": 0,
            "asks": 0,
            "turn": 0,  # the last turn of a user's that the model itself heard (the ears alone may hear others)
            # the one of those in which the voice last named, through its tool, something for the creature to do; a face for it
            "moved": None,
            "faced": None,
            "told": 0.0,  # when the voice was last told what had happened to the creature (seen)
        }
        self.lines: asyncio.Queue = asyncio.Queue()  # what the model wrote, to be read out by the other voice
        # A meeting: the model is given the microphone only from an utterance that names it; the ears hear everything.
        self.gate: dict[str, Any] = {"open": not self.names, "opening": False, "touched": 0.0}
        self.recent: deque[bytes] = deque(maxlen=150)  # the microphone's last 3 s, as the model heard them
        self.loop = asyncio.get_running_loop()
        self.ended: list[asyncio.Future] = [self.loop.create_future()]  # resolves when the current stream ends by itself

        self.over = self.args.sonic_asides == "over"

        self.carried: dict | None = None  # an answer of the expert's whose stream is gone, for the next to ask (bring)
        self.watching: dict[str, Any] = {"busy": False, "again": False, "turn": 0, "wrote": "", "told": (0, 0)}

        self.loose: set[asyncio.Future] = set()  # what is being done beside the conversation and outlives it (aside)
        self.working: set[asyncio.Future] = set()  # what is being done for the conversation, and ends with it (spawn)
        # One stream is put in another's place at a time: two at once would each let go of the same old one, and
        # the first of the new ones would be left open with nobody hearing it.
        self.replacing = asyncio.Lock()
        self.current: wire.Link  # the stream the conversation is on, from run() on
        self.pumps: dict[int, asyncio.Future] = {}  # what hears each stream out, by the stream's id
        self.began = 0.0  # when the first stream was open
        self.marked: set[str] = set()  # the firsts already printed (mark)

    async def run(self) -> None:
        """From the first stream opening to the last page going out."""
        opening = time.monotonic()
        try:
            self.current = await self.connect(self.history_of(self.turns))
        except Exception as error:  # noqa: BLE001 - not signed in, no access to the model, ...
            print(f"sonic session failed: {error}", flush=True)
            if ROOMS.get(self.room.key) is self.room:
                del ROOMS[self.room.key]
            while not self.room.inbox.empty():  # whoever has come meanwhile is told, and let go
                p, what = self.room.inbox.get_nowait()
                if what == "join" and not p.ws.closed:
                    await p.ws.send_json({"type": "error", "error": {"message": f"Nova Sonic を始められません: {error}"}})
                    await p.ws.close()
            return

        self.began = time.monotonic()

        print(f"  (the first stream opened in {self.began - opening:.2f} s)", flush=True)
        if self.clips_of not in speech.HOLD:
            speech.HOLD[self.clips_of] = []
            # Kept: a task nobody holds may be thrown away before it is done.
            speech.MAKING.append(
                asyncio.ensure_future(
                    speech.synthesize(self.tts, self.speaker, self.holds, speech.HOLD[self.clips_of]) if self.tts else speech.record(self.args, self.voice)
                )
            )
        print(f"sonic session  {wire.MODEL}  {f'VOICEVOX {self.speaker}' if self.tts else self.voice}  room {self.room.key}", flush=True)

        self.pumps[id(self.current)] = asyncio.ensure_future(self.pump(self.current))

        tasks: list[asyncio.Future] = [asyncio.ensure_future(work) for work in (self.up(), self.renew(), self.avatar.live(), self.tick())]
        if self.tts:
            tasks.append(asyncio.ensure_future(self.read()))
        if self.callable_by:
            tasks.append(asyncio.ensure_future(self.watch()))
        failure: BaseException | None = None
        recovered = 0.0
        try:
            while True:
                await asyncio.wait([tasks[0], self.ended[0]], return_when=asyncio.FIRST_COMPLETED)
                if tasks[0].done():
                    failure = tasks[0].exception()
                    break
                # The stream ended under the conversation (its time was up, or it broke): go on in a new one, once.
                reason = self.ended[0].result()
                self.ended[0] = self.loop.create_future()
                if time.monotonic() - recovered < 30:
                    failure = reason or RuntimeError("the stream keeps ending")
                    break
                recovered = time.monotonic()
                print(f"sonic stream ended by itself ({why(reason)}): starting another", flush=True)
                self.tell("接続が切れたので、つなぎ直している", "renew")
                try:
                    await self.switch()
                except Exception as error:  # noqa: BLE001
                    failure = error
                    break
            if failure:
                print(f"sonic session ended: {why(failure)}", flush=True)
                await self.room.send_json({"type": "error", "error": {"message": f"Nova Sonic との接続が切れました: {failure}"}})
        finally:
            if ROOMS.get(self.room.key) is self.room:
                del ROOMS[self.room.key]  # whoever comes from now on begins another
            # The expert being asked, a gate being opened, a summary being written: none of it has anyone to be for now.
            tasks += list(self.working) + self.memory.pending()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self.director:
                await self.director.close()
            last = self.current
            self.current = None  # type: ignore[assignment]  # over: no stream is the conversation's any more
            await self.retire(last)
            for pump in self.pumps.values():
                pump.cancel()
            while not self.room.inbox.empty():  # whoever came in the meantime is in the room too, to be told it is over
                p, what = self.room.inbox.get_nowait()
                if what == "join":
                    self.members.append(p)
            for p in self.members:
                if p.ears:
                    await p.ears.close()
            seconds = int(time.monotonic() - self.began)
            print(f"sonic session closed: {seconds} s  room {self.room.key}", flush=True)
            await self.room.send_json({"type": "session.closed", "usage": {"seconds": seconds}})
            for p in list(self.members):
                p.leave()
            # Each is told so before its socket is closed; one that is not taking it is not waited for long.
            await asyncio.gather(*(p.written(3) for p in list(self.members)))
            for p in list(self.members):
                if not p.ws.closed:
                    await p.ws.close()

    def aside(self, work: Coroutine) -> None:
        """Something to be done beside the conversation, which does not wait for it."""
        task = asyncio.ensure_future(work)
        self.loose.add(task)  # kept: a task nobody holds may be thrown away before it is done
        task.add_done_callback(self.loose.discard)

    def spawn(self, work: Coroutine) -> asyncio.Future:
        """Something done for the conversation beside its main course: it ends when the conversation does."""
        task = asyncio.ensure_future(work)
        self.working.add(task)
        task.add_done_callback(self.working.discard)
        task.add_done_callback(lambda done: done.cancelled() or done.exception())  # looked at, so that it is not complained of
        return task

    def post(self, data: dict) -> None:
        """To every page, without waiting for it."""
        sending = asyncio.ensure_future(self.room.send_json(data))
        sending.add_done_callback(lambda task: task.cancelled() or task.exception())

    def tell(self, text: str, key: str = "", done: bool = False) -> None:
        """What is going on behind the voice, for the page to show: with a key, something that takes a while, until done."""
        self.post({"type": "activity", "text": text, "key": key, "done": done})

    def spoken(self, turn: dict) -> str:
        return transcript.spoken(turn, self.room.many)

    def named(self, turn: dict) -> dict:
        return {"name": turn["name"]} if self.room.many and turn.get("name") else {}

    def roster(self) -> dict:
        return {
            "type": "room.members",
            "room": self.room.key,
            "members": [p.name for p in self.members],
            "floor": self.floor["p"].name if self.floor["p"] else None,
            "muted": [p.name for p in self.members if p.muted],
            "many": self.room.many,
        }

    def give(self, p: Participant | None) -> None:
        """The model hears ``p``'s microphone from now on (None: nobody's)."""
        if self.floor["p"] is p:
            return
        self.floor["p"] = p
        self.room.floor = p.name if p else None
        if p:
            if self.floor["was"] is not p:
                self.recent.clear()  # the last one's words: not the beginning of this one's, should a new stream be played it
            self.floor["was"], p.quiet = p, 0.0
            if self.current:
                self.current.whose = p
            self.asides[0] = Asides(kept=self.args.sonic_asides == "keep")
        if self.room.many:
            print(f"floor: {p.name if p else 'nobody'}", flush=True)
            self.post(self.roster())

    async def connect(self, history: list[dict], summary: str = "") -> wire.Link:
        """A stream to the model, told who it is and what has been said so far, and listening."""
        link = await wire.open(self.args.aws_region, self.args.aws_profile, told=history)
        past: list[dict] = []
        how = self.args.sonic_history
        for index, turn in enumerate(history if how != "script" else []):
            said = turn["text"]
            if how == "reminder" and turn["role"] == "user" and index + 1 < len(history) and history[index + 1].get("asked"):
                said += "\n<system-reminder>この発言には ask_expert を呼んで、届いた答えを伝えた。</system-reminder>"
            if how == "reminder" and turn["role"] == "user" and (events := transcript.after(history, index)):
                # Put with the user's words, as the note above is: a note in its own would be its to say again.
                said += f"\n<system-reminder>この発言のあとに部屋で起きたこと：{'。'.join(events)}。</system-reminder>"
            past += wire.text(f"past-{index}", "USER" if turn["role"] == "user" else "ASSISTANT", said)
        tools = [
            wire.tool(
                prompts.TOOL,
                "知識、計算、調べもの、考える必要のある質問を、裏の係に聞く。",
                {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
            )
        ]
        if self.names:
            tools.append(
                wire.tool(
                    prompts.LEAVE,
                    "自分とのやりとりが終わったとき、または聞こえた発言が自分に向けたものでないときに、会話から下がって聞くだけに戻る。",
                    {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]},
                )
            )
        if self.args.sonic_body in ("sonic", "both"):
            tools.append(character.SPEC)
        if self.args.sonic_body == "both":
            tools.append(character.SPEC_LOOK)  # moved by others too, it can find out where it is
        await self._begin(
            link,
            {
                "sessionStart": {
                    "inferenceConfiguration": {"maxTokens": 1024, "topP": 0.9, "temperature": 0.7},
                    "turnDetectionConfiguration": {"endpointingSensitivity": self.args.sonic_endpointing},
                }
            },
            {
                "promptStart": {
                    "promptName": wire.PROMPT,
                    "textOutputConfiguration": wire.PLAIN,
                    "audioOutputConfiguration": {**wire.AUDIO, "voiceId": self.voice},
                    "toolUseOutputConfiguration": {"mediaType": "application/json"},
                    "toolConfiguration": {"tools": tools},
                }
            },
            *wire.text(
                "system",
                "SYSTEM",
                prompts.INSTRUCTIONS.format(persona=self.persona, pace=voice.PACES[self.args.pace])
                + (character.BODY if self.args.sonic_body == "haiku" else character.BODY_TOOL)
                + (prompts.MEETING.format(name=self.names[0]) if self.names else "")
                + (prompts.ROOM if self.room.many else "")
                + (transcript.script(history) if how == "script" and history else "")
                + (f"\n\nこの会話の、前のほうの覚え書き（ここより後のやりとりは続けて渡す）:\n{summary}" if summary else ""),
            ),
            *past,
            wire.microphone(),
        )
        return link

    async def _begin(self, link: wire.Link, *events: dict) -> None:
        """The first things said on a stream just opened; one that cannot be told them is closed, nobody else having it."""
        try:
            await link.send(*events)
        except BaseException:
            self.aside(link.close())
            raise

    def history_of(self, those: list[dict]) -> list[dict]:
        return transcript.history(those, named=self.room.many)

    def to_tell(self) -> list[dict]:
        """What a new stream is told word for word: the turns after the notes."""
        return self.history_of(self.turns[self.memory.upto :])

    def happened(self, line: str, kept: bool) -> None:
        """Something has happened to the creature (Body's ``note``): for the voice when it looks around, and, what it
        did on the conversation's account, kept with what was said."""
        self.journal.append((time.monotonic(), line))
        if kept:
            self.log.happened(line)

    def seen(self) -> dict:
        """What a tool's result tells the voice of its body and the room: what has happened since it was last told,
        as it was written down, and how things are now."""
        now = time.monotonic()

        def ago(at: float) -> str:
            seconds = int(now - at)
            return f"{seconds // 60} 分前" if seconds >= 60 else f"{max(seconds, 1)} 秒前"

        # Since this stream was last told: one that took another's place knows what was said and done on the
        # conversation's account (connect), and of the rest nothing, so it is told the last of it over again.
        lines = [f"{ago(at)}　{line}" for at, line in self.journal if at > max(self.state["told"], now - FRESH)]
        self.state["told"] = now
        return {"様子": "\n".join([*lines, f"いま　{self.avatar.now()}"])}

    async def moved(self, event: dict, own: bool = False) -> None:
        """The creature in the pages' room is to move, by the voice's words or by the voice itself (``own``): said when, after the last words heard."""
        print(
            f"  {(self.now() - self.state['heard']) / 1000:5.2f} s  [moved] {json.dumps({k: v for k, v in event.items() if k != 'type'}, ensure_ascii=False)}",
            flush=True,
        )
        await self.avatar.move(event, own)

    async def directed(self, event: dict) -> None:
        """What Haiku would have the creature do on the voice's words: but for what the voice has named itself,
        something to do or a face, in the turn those words were said in or since (Haiku's answer may come a turn late)."""
        of = self.director.of if self.director else None
        for key, named in (("do", self.state["moved"]), ("expression", self.state["faced"])):
            if key in event and named is not None and of is not None and named >= of:
                print(f"  (the voice has named its own: not {key} {event[key]})", flush=True)
                event = {k: v for k, v in event.items() if k != key}
        if len(event) < 2:  # nothing but its type
            return
        await self.moved(event)

    async def send(self, *events: dict) -> None:
        """To the stream that is the conversation's now."""
        await self.current.send(*events)

    def over_for(self, link: wire.Link, reason: Exception | None) -> None:
        """``link`` has ended: said once, and only if it is still the conversation's, so that another is begun."""
        if link is self.current and not link.gone and not self.ended[0].done():
            link.gone = True
            self.ended[0].set_result(reason)

    async def feed(self, *events: dict) -> None:
        """The microphone, to the stream that is the conversation's now.

        A stream that has just ended takes no more, and a frame finds that out before the stream's own end is heard:
        that is the stream's end, not the room's. The frames until another is begun are let go (the last second of
        them is kept, and told to the new one if it comes in the middle of a sentence)."""
        link = self.current
        if link.gone:
            return
        try:
            await link.send(*events)
        except Exception as error:  # noqa: BLE001 - whatever it was, this stream is over
            self.over_for(link, error)

    def mark(self, what: str) -> None:
        """When something first happens in the room: where a slow beginning goes."""
        if what not in self.marked:
            self.marked.add(what)
            print(f"  ({what}: {time.monotonic() - self.began:.2f} s into the room)", flush=True)

    async def admit(self, p: Participant) -> None:
        """A page comes into the room: it gets its own ears, the talk so far, and who else is there."""
        if self.args.sonic_transcribe:
            # A second pair of ears: the model hears Japanese less well than Amazon Transcribe does, and what
            # it hears cannot be corrected; but what is kept of the conversation can be Transcribe's.
            p.ears = TranscribeSession(self.args.aws_region, self.args.aws_profile, vocabulary=self.args.transcribe_vocabulary)
            p.ears.on_result = lambda start, end, text, partial: self.heard(p, start, end, text, partial)
            whose = lambda: f"{p.name} の " if self.room.many else ""  # noqa: E731 - asked when it happens: the room may have filled since
            p.ears.on_lost = lambda why: self.tell(f"{whose()}Transcribe が切れた。つなぎ直している（{why}）")
            p.ears.on_back = lambda: self.tell(f"{whose()}Transcribe につなぎ直した")
        # What is told to everyone from here on waits for this page until it has been given the talk so far (as it
        # stands at this moment): otherwise a turn being said just now would reach it twice, as it is said and in the past.
        p.held = []
        self.room.number(p)
        self.members.append(p)
        self.people[p.id] = p
        first = len(self.members) > 1 and not self.room.many
        if first:
            self.room.many = True  # from here on, who said what is kept; the model is told so when a stream next begins
        # The last few turns word for word, and a summary of the rest: the same for whoever comes in, first time or back.
        cut = max(0, len(self.turns) - RECENT)
        past = [
            {"role": t["role"], "text": t["text"].strip(), **({"id": t["id"]} if t.get("id") else {}), **self.named(t)}
            for t in self.turns[cut:]
            if t["text"].strip()
        ]
        print(f"room {self.room.key}: {p.name} came in ({len(self.members)} in the room)", flush=True)
        try:
            started = {"type": "session.started", "session": {"id": "sonic"}, "room": self.room.key, "name": p.name, "gate": self.room.gate}
            await self.room.send_json(started, to=[p])
            await self.room.send_json(self.avatar.state(), to=[p])  # where the creature is now, walking or not
            if len(self.people) > 1:
                await self.room.send_json({"type": "room.history", "turns": past, "earlier": cut > 0}, to=[p])
        finally:
            await self.room.release(p)
        if len(self.people) > 1:
            if cut:
                self.spawn(self.catch_up(p, cut))
            self.tell(f"{p.name} が入った（声と人物は、この部屋を始めた人の設定のまま）")
        else:
            self.tell("Nova Sonic につながった" + ("（Transcribe も聞いている）" if self.args.sonic_transcribe else ""))
        if first and self.callable_by and not self.names:
            # The first time there are several: they have each other to talk to, and the model would answer everything
            # they say. Once: whoever switches it back means it, and it is theirs from then on.
            self.tell("何人かになったので、会議モードにする（スイッチでいつでも戻せる）")
            self.spawn(self.regate(True))
        if not p.number:
            self.unheard(p, "部屋がいっぱいで、あなたの声はほかの人に届かない（誰かが出ると届く）")
        self.post(self.roster())

    def unheard(self, p: Participant, text: str) -> None:
        """Told to ``p`` alone, about its own voice and the others."""
        telling = asyncio.ensure_future(self.room.send_json({"type": "activity", "text": text, "key": "", "done": False}, to=[p]))
        telling.add_done_callback(lambda task: task.cancelled() or task.exception())

    async def leave(self, p: Participant) -> None:
        """A page has gone: its turns are closed, and the floor is let go if it had it."""
        if p not in self.members:
            return
        self.members.remove(p)
        for one in self.members:  # its number is free: whoever came into a full room and got none has it, and is heard
            if not one.number:
                self.room.number(one)
                if one.number:
                    self.unheard(one, "あなたの声がほかの人に届くようになった")
        self.log.close_open(of=p.id)
        if self.floor["p"] is p:
            self.give(None)
        if p.ears:
            closing = asyncio.ensure_future(p.ears.close())
            closing.add_done_callback(lambda task: task.cancelled() or task.exception())
        print(f"room {self.room.key}: {p.name} left ({len(self.members)} in the room)", flush=True)
        if self.members:
            self.tell(f"{p.name} が出た")
            self.post(self.roster())

    def now(self) -> int:
        return int((time.monotonic() - self.began) * 1000)

    async def play(self, pcm: bytes) -> None:
        """The voice, to every page; and until when they will be playing it, as far as can be told from here."""
        cut = self.state["cut"]
        self.state["until"] = max(time.monotonic() + 0.25, self.state["until"]) + len(pcm) / 48000
        for at in range(0, len(pcm), FRAME):  # a sentence in one frame is more than some carriers pass
            if cut != self.state["cut"]:
                return  # cut in on between two frames: the pages have dropped what they had, and get no more of it
            await self.room.send_bytes(pcm[at : at + FRAME])
            await asyncio.sleep(0)  # the pages' writers, and whoever cuts in, between two frames

    async def hush(self) -> None:
        """Someone has cut in: what is waiting to be played, or to be read out, is dropped, on every page."""
        self.state["until"], self.state["cut"] = 0.0, self.state["cut"] + 1
        while not self.lines.empty():
            self.lines.get_nowait()
        if self.faster:
            self.faster.reset()
        await self.room.send_json({"type": "clear"})

    async def stopped(self) -> None:
        """The model has stopped at a sound from the user, and what it had not yet said is gone from its side.

        Mostly its side is ahead: the words (and the voice) of a reply come long before they are played.
        So when asides are to be talked over, what has arrived is played to the end; only a sound that
        lasts (see ``up``) puts the voice down.
        """
        if self.over:
            if time.monotonic() < self.state["until"]:
                print("  (the model stopped at a sound; what it had begun to say is said to the end)", flush=True)
        else:
            await self.hush()

    async def read(self) -> None:
        """The other voice reads what the model writes, a phrase or two at a time so that it starts soon."""
        while True:
            cut, text = await self.lines.get()
            for piece in speech.pieces(text):
                if cut != self.state["cut"]:
                    break
                began = False
                try:
                    # As the engine makes it, where it can: the beginning is heard while the rest is still being made.
                    async for samples in self.tts.stream(piece, self.speaker):
                        if cut != self.state["cut"]:
                            break
                        if not began:
                            began = True
                            print(f"  {(self.now() - self.state['heard']) / 1000:5.2f} s  [voicevox] {piece}", flush=True)
                        await self.play(speech.pcm16(samples))
                except Exception as error:  # noqa: BLE001
                    print(f"  (not read{' to the end' if began else ''}: {piece}: {error})", flush=True)
                    continue
                if cut != self.state["cut"]:
                    break

    def note(self, role: str, text: str, who: Participant | None = None) -> dict:
        """A turn of the transcript, begun or gone on with. A user's is someone's: ``who``, or whoever the model is hearing (or heard last)."""
        turn, begun = self.log.note(role, text, (who or self.floor["p"] or self.floor["was"]) if role == "user" else None)
        if begun:
            self.memory.grown()
        return turn

    def heard(self, p: Participant, start: float, end: float, text: str, partial: bool) -> None:
        """What ``p``'s ears made of a stretch of its microphone: it replaces the model's hearing of the turn of p's it falls in."""
        if not text.strip():
            return
        self.mark("Transcribe's first result")
        p.ear["reach"] = max(p.ear["reach"], end)
        called = p in self.members and any(name in transcript.plain(text) for name in self.names)  # not by the last words of one who has gone
        if called and not self.gate["open"] and not self.gate["opening"]:
            self.gate["opening"] = True
            self.spawn(self.call(p, start, end))
        if partial:
            p.ear["partial"] = ((start + end) / 2, text)
            return
        p.ear["partial"] = None
        middle = (start + end) / 2
        turn, begun = self.log.heard(p, middle, text)
        if begun:
            self.memory.grown()
        print(
            f"transcribe <- {f'{p.name}: ' if self.room.many else ''}{text}"
            + (f"   (sonic: {turn['sonic'].strip()})" if turn["sonic"].strip() else "   (sonic: nothing)"),
            flush=True,
        )
        self.post(
            {
                "type": "session.input_transcript.other",
                "turn": turn["id"],
                "text": turn["heard"],
                "same": transcript.same(turn["heard"], turn["sonic"]),
                **self.named(turn),
            }
        )

    async def script(self) -> list[dict]:
        """The transcript for Opus: both hearings of what was said, the ears' of the words just said final or not."""
        listening = [p for p in self.members if p.ears]
        patience = time.monotonic() + 0.6
        while any(p.ear["reach"] < p.ear["ended"] - 0.5 for p in listening) and time.monotonic() < patience:
            await asyncio.sleep(0.02)
        copy = self.log.with_partials({p.id: p.ear["partial"] for p in listening if p.ear["partial"]})
        return [{"role": turn["role"], "text": transcript.told(turn, self.room.many)} for turn in copy]

    async def catch_up(self, p: Participant, upto: int) -> None:
        """Tell a page that has come in what was said before what it was shown."""
        text = await self.memory.recalled(upto)
        if p in self.members:
            await self.room.send_json({"type": "room.summary", "text": text}, to=[p])

    async def expert(self, use: dict, link: wire.Link) -> None:
        """Opus answers what the model asked, as the tool's result.

        The call does not hold the conversation up: the model goes on listening and
        answering, and comes back to the question when the result arrives. It does not
        say that it is looking, and telling it to (a note slipped into the conversation)
        made it invent notes and answers of its own; so a word in its voice, recorded
        beforehand, is played instead, and the model's side of things stays as it is.
        """
        self.state["asking"] += 1
        self.state["asks"] += 1
        after = (self.log.last_user() or {"id": 0})["id"]  # the turn it is asked for
        await self.avatar.asking(True)
        try:
            try:
                question = json.loads(use.get("content") or "{}").get("question", "")
            except ValueError:
                question = ""
            key = "ask-" + use.get("toolUseId", "")
            # Known limitation: while it waits, and the user goes on talking, the model may ask the same thing
            # again. Both are answered, the second some time after the first and by what has been said since.
            # Telling a repeated question from another one by its wording is not reliable (a rephrasing is
            # missed, two questions of one pattern are taken for one), and the conversation survives it.
            brought, self.carried = self.carried, None
            if brought and time.monotonic() < brought["until"]:
                # Asked already, of a stream that is gone, and answered: this stream was put the question to be given it.
                question, after = brought["question"], brought["after"]
                self.tell(f"Opus の答えは届いている。Nova Sonic に渡す: {question}", key)
                answer = self.loop.create_future()
                answer.set_result(brought["answer"])
            else:
                self.tell(f"Opus に質問: {question}", key)
                answer = asyncio.ensure_future(_whole(expert.think(await self.script(), question, tell=self.tell)))
                brought = None
            clips = speech.HOLD.get(self.clips_of)
            if clips and not self.state["speaking"] and not brought:
                # Never the one said last: the same words twice running sound like a machine.
                phrase, pcm = random.choice([clip for clip in clips if clip[0] != self.state.get("held")] or clips)
                self.state["held"] = phrase
                self.note("assistant", phrase + " ")
                wait = self.now() - self.state["heard"]
                print(f"  {wait / 1000:5.2f} s  [clip] {phrase}", flush=True)
                await self.room.send_json({"type": "session.output_transcript.delta", "delta": phrase + " ", "start_ms": self.now(), "wait_ms": wait})
                await self.play(pcm if self.tts else speech.paced(pcm, self.args.speed))
            found = await answer
            if not brought:
                await asyncio.sleep(float(os.environ.get("DUPLEX_EXPERT_DELAY", "0")))  # for trying out a slow answer
            if link is not self.current:
                print("  (the answer came after the stream that asked was replaced: brought to the one there is now)", flush=True)
                self.tell("Opus の答えが届いたが、つなぎ直しと重なった。今の接続に聞き直させて伝える", key, done=True)
                self.spawn(self.bring({"question": question, "answer": found, "after": after}))
                return
            # Marked before it is given, for the model may begin to say it at once; unmarked if it could not be given.
            given = self.state["opus"] = {"question": question, "answer": found, "after": after}
            try:
                await link.send(*wire.tool_result(use["toolUseId"], {"answer": found}, "tool-" + uuid.uuid4().hex[:8]))
            except BaseException:
                if self.state["opus"] is given:
                    self.state["opus"] = False
                self.tell("Opus の答えが届いたが、Nova Sonic に渡せなかった", key, done=True)
                raise
            self.tell("Opus の答えが届いた。Nova Sonic が伝える", key, done=True)
        finally:
            self.state["asking"] -= 1
            if not self.state["asking"]:
                await self.avatar.asking(False)

    async def bring(self, given: dict) -> None:
        """An answer whose stream is gone is told by the stream there is now.

        Only the stream that asked can be given a tool's result. So the user's question is put to this one once more,
        in writing, as the user's (as ``oversee`` does): it asks the expert in the usual way, and is given the answer
        there already is, at once.
        """
        asked = next((turn for turn in self.turns if turn["role"] == "user" and turn["id"] == given["after"]), None)
        words = (asked["text"].strip() if asked else "") or given["question"]
        # Written to while it speaks, the voice takes itself to be cut in on; while it hears, the words would be mixed.
        patience = time.monotonic() + 20
        while time.monotonic() < patience and (self.state["hearing"] or not self.lines.empty() or time.monotonic() < self.state["until"] + 0.3):
            await asyncio.sleep(0.1)
        link = self.current
        if not link or link.gone:
            print("  (no stream to bring the expert's answer to: not told)", flush=True)
            return
        self.carried = {**given, "until": time.monotonic() + CARRIED}
        self.watching["wrote"], link.fresh = words, False
        print(f"  (put to the new stream again, to be given the answer there is: {words})", flush=True)
        try:
            await link.send(*wire.text("again-" + uuid.uuid4().hex[:8], "USER", words, interactive=True))
        except Exception as error:  # noqa: BLE001 - that stream is over too
            self.carried = None
            print(f"  (the expert's answer could not be brought to the new stream: {error})", flush=True)

    async def oversee(self) -> None:
        """Haiku reads what the voice has just said, and what it should have asked the expert and did not is asked of it again.

        The voice now and then says it is asking and calls nothing, or lets a question go by that came just as
        an answer did. Its instructions forbid both, and it does both. So the question is put to it once more, in
        writing, as the user's: it then asks the expert in the usual way, and the answer comes back as any other.
        Once for a turn of the user's: if that does not make it ask, nothing will.
        """
        if self.watching["busy"]:
            self.watching["again"] = True  # what has been said meanwhile is read next
            return
        self.watching["busy"] = True
        try:
            while True:
                self.watching["again"] = False
                link, asks = self.current, self.state["asks"]
                last = self.log.last_user()
                if last and last["id"] != self.watching["turn"] and not self.state["asking"] and self.gate["open"] and not link.fresh:
                    began = time.monotonic()
                    recent = [
                        {"role": t["role"], "text": self.spoken(t), **({"asked": t["asked"]} if t.get("asked") else {})}
                        for t in self.turns[-6:]
                        if t["text"].strip()
                    ]
                    try:
                        kind, question = await unasked(recent)
                    except Exception as error:  # noqa: BLE001 - the conversation goes on unwatched
                        print(f"  (not watched: {error})", flush=True)
                        kind, question = "", ""
                    if kind == "B" and not (self.watching["told"][1] == last["id"] != self.watching["told"][0]):
                        # A question is let go by when the answer to an earlier one comes just as it is asked, and
                        # the voice tells that answer only. The fast model sees questions let go by in any talk
                        # (an answer of the voice's own, a question back), so it is believed of that moment only.
                        print(f"  (the watcher's B not taken up, no answer to an earlier question having just been told: {question})", flush=True)
                        kind, question = "", ""
                    if kind == "B":
                        # The user's own words again. Left to word the question, the fast model now and then
                        # words the one before it, which has been answered.
                        question = last["text"].strip() or question
                    # Written to while it speaks, the voice takes itself to be cut in on, and what it was saying is dropped.
                    patience = time.monotonic() + 20
                    while question and time.monotonic() < patience and (not self.lines.empty() or time.monotonic() < self.state["until"] + 0.3):
                        await asyncio.sleep(0.1)
                    still = self.log.last_user()
                    if (
                        question
                        and link is self.current
                        and asks == self.state["asks"]
                        and not self.state["asking"]
                        and still is last
                        and not self.state["hearing"]
                        and self.gate["open"]
                    ):
                        self.watching["turn"], self.watching["wrote"] = last["id"], question
                        print(f"  {time.monotonic() - began:5.2f} s  [watch] not asked of the expert, so put to the voice again: {question}", flush=True)
                        self.tell(f"Haiku: 裏の係に聞いていなかったので、聞き直させた: {question}")
                        await link.send(*wire.text("again-" + uuid.uuid4().hex[:8], "USER", question, interactive=True))
                    elif question:
                        print(f"  (the watcher's question came too late to be put: {question})", flush=True)
                if not self.watching["again"]:
                    break
        finally:
            self.watching["busy"] = False

    def watch_said(self) -> None:
        self.spawn(self.oversee())

    async def up(self) -> None:
        """What the pages send, in the order it arrives: who comes and goes, their microphones, what they ask for.

        Returns when the room is empty: at once when the last one says goodbye, after GRACE when it just went away.
        """
        while True:
            try:
                p, message = await (asyncio.wait_for(self.room.inbox.get(), GRACE) if not self.members and self.people else self.room.inbox.get())
            except TimeoutError:
                print(f"room {self.room.key}: nobody came back", flush=True)
                return
            if message == "join":
                await self.admit(p)
                continue
            if message is None:
                await self.leave(p)
                continue
            if p not in self.members:
                continue
            if message.type == aiohttp.WSMsgType.BINARY:
                if p.packs:
                    await self.unpack(p, message.data)
                else:
                    await self.hear(p, message.data)
            elif message.type == aiohttp.WSMsgType.TEXT:
                event = json.loads(message.data)
                if event.get("type") == "session.close":
                    if self.members == [p]:
                        return  # the last one: the conversation is over
                    await self.room.send_json({"type": "session.closed", "usage": {"seconds": int(time.monotonic() - self.began)}}, to=[p])
                    p.leave()  # and its socket's end takes it out of the room
                if event.get("type") == "session.gate":
                    self.spawn(self.regate(bool(event.get("on"))))
                if event.get("type") == "session.mute":
                    self.mute(p, event.get("on") is True)
                if event.get("type") == "session.packs" and event.get("on") is False:
                    self.unpacked(p)

    def unpacked(self, p: Participant) -> None:
        """``p``'s page packs its microphone no more (its encoder failed): what it sends from here on is samples, as
        from a page that never did."""
        p.packs, p.unpacker = False, None
        p.packed.clear()

    def mute(self, p: Participant, on: bool) -> None:
        """``p``'s microphone is muted, or is not any more: muted, its page sends none of it, and nothing here waits for any.

        What its frames did besides being heard is done without them: the model is let go of at once (its quiet
        cannot be counted), its ears are told there is no more for now (a second of silence first, for them to finish
        what they have), and the stream is kept going by somebody else's microphone, or by ``tick``."""
        if p.muted == on:
            return
        p.muted = on
        if on:
            if self.floor["p"] is p:
                self.give(None)
            p.before.clear()
            p.packed.clear()
            p.lately.clear()
            p.still = float("inf")
            if p.ears:
                p.ears.feed(np.zeros(24000, dtype=np.float32))
                p.ears.pause()
        print(f"room {self.room.key}: {p.name} {'muted' if on else 'unmuted'}", flush=True)
        self.post(self.roster())

    def pacer(self) -> Participant | None:
        """Whose microphone keeps the stream going while the model is listening to nobody: the first that sends one."""
        return next((p for p in self.members if not p.muted), None)

    async def tick(self) -> None:
        """With pages in the room and no microphone coming from any (all muted), the stream is kept going from here: silence, at a microphone's pace."""
        at = time.monotonic()
        while True:
            at = max(at + 0.02, time.monotonic() - 0.1)  # held up for longer than that, what was missed is not made up for
            await asyncio.sleep(max(0.0, at - time.monotonic()))
            if self.members and self.pacer() is None and not self.gate["opening"]:
                await self.feed(wire.SILENCE)

    def pass_on(self, p: Participant, data: bytes, loud: bool) -> None:
        """A frame of ``p``'s microphone, for the others in the room to hear, whoever the model is listening to.

        While ``p`` is speaking: from just before its voice is loud, until it has been quiet for TRAIL."""
        if loud:
            if p.still > TRAIL * 48000:
                for frame in p.before:  # none of these was passed on
                    self.room.pass_on(p, frame)
                for packet in p.packed:
                    self.room.pass_on(p, packet, OPUS)
                p.before.clear()
                p.packed.clear()
            p.still = 0
        else:
            p.still += len(data)
        if p.still <= TRAIL * 48000:
            self.room.pass_on(p, data)
        else:
            p.before.append(data)  # kept for when its voice is next loud: what was passed on is not passed on again

    async def unpack(self, p: Participant, packet: bytes) -> None:
        """A frame of ``p``'s microphone as its page packed it (Opus): unpacked, it is heard as any frame is; and the
        packet itself is passed on, while the samples are, to those who take packets (``pass_on``)."""
        if p.muted:
            return
        p.unpacker = p.unpacker or Unpacker()
        samples = p.unpacker.unpack(packet)
        if samples is None:
            return  # no packet: nothing to hear, and nothing to pass on
        await self.hear(p, samples)
        if not p.muted and p.packs:
            if p.still <= TRAIL * 48000:
                self.room.pass_on(p, packet, OPUS)
            else:
                p.packed.append(packet)

    async def hear(self, p: Participant, data: bytes) -> None:
        """A frame of ``p``'s microphone: its ears hear all of it; the model, only whoever has the floor.

        The others in the room hear it too, where they ask to (``pass_on``). The model hears one microphone. In a meeting, the floor is given to whoever names it (see ``call``).
        Otherwise, alone in the room, one has it all the time; with several, whoever speaks up when nobody has it,
        until RELEASE of quiet. Frames of nobody's keep the stream alive as silence, at the pace of the first page
        that sends any (``pacer``).
        """
        if not data or len(data) % 2:
            return  # not 16-bit samples: nothing a page's microphone sends, and nothing to hear or to pass on
        if p.muted:
            return  # sent before its page knew, or by a page that does not do as it says
        self.mark("a microphone's first frame")
        if self.room.inbox.qsize() > 50:
            self.mark("more than a second of the microphones waiting")
        if p.ears:  # all of it, asides too
            p.ears.feed(np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768)
        loud = is_loud(data)
        self.pass_on(p, data, loud)
        pacer = self.pacer() is p
        if self.names:
            p.tape.append((p.at(), data))
            if not self.gate["open"] or self.floor["p"] is not p:
                if pacer and not self.gate["opening"] and not (self.gate["open"] and self.floor["p"]):
                    await self.feed(wire.SILENCE)  # nothing of the meeting
                return
        else:
            if self.floor["p"] is None and (len(self.members) == 1 or loud):
                self.give(p)
                for frame in list(p.lately):  # the beginning of what it said, just before it was loud enough
                    self.recent.append(frame)
                    await self.feed(wire.audio(frame))
            p.lately.append(data)
            if self.floor["p"] is not p:
                if self.floor["p"] is None and pacer:
                    await self.feed(wire.SILENCE)
                return
            p.quiet = 0.0 if loud else p.quiet + len(data) / 48000
            if len(self.members) > 1 and p.quiet > RELEASE and not self.state["hearing"]:
                self.give(None)  # after this frame
        playing = time.monotonic() < self.state["until"]
        frames = self.asides[0].feed(data, playing)
        if self.args.sonic_asides != "keep":
            frames = [data]  # the model hears everything; "over": the asides are only told from interruptions
        if self.asides[0].meant:
            # More than an aside: the voice stops now, before the model has even heard why.
            self.asides[0].meant = False
            if playing and self.args.sonic_asides != "pass":
                await self.hush()
        for frame in frames:
            self.recent.append(frame)
            await self.feed(wire.audio(frame))
            self.mark("the first frame to the model")

    async def regate(self, on: bool) -> None:
        """A meeting from here on (the model answers only when named), or a conversation with one person again."""
        if on == bool(self.names) or (on and not self.callable_by):
            if on and not self.callable_by:
                self.tell("会議モードにできない（サーバーに呼び名が設定されていない）")
            # Nothing changes: the page that asked is told how it is, as are the others.
            await self.room.send_json({"type": "room.gate", "on": bool(self.names)})
            return
        self.shut()
        self.names[:] = self.callable_by if on else []
        self.room.gate = on
        await self.room.send_json({"type": "room.gate", "on": on})  # to everyone: one page's switch is the room's
        self.gate["open"], self.gate["opening"] = not on, False
        for p in self.members:
            p.tape.clear()
        print(f"gate {'on: the model answers when named' if on else 'off: the model hears everything'}", flush=True)
        self.tell("会議モードにした（名前を呼ばれたときだけ答える）" if on else "1 対 1 に戻した（すべての発言に答える）")
        try:
            await self.switch()  # the instructions and the tools of a meeting are a stream's from its beginning
        except Exception as error:  # noqa: BLE001
            print(f"  (no new stream for it: {error})", flush=True)

    async def down(self, link: wire.Link) -> None:
        """What a stream sends, each kind of event to its own method below."""
        on = {
            "audioOutput": self.voiced,
            "userSpeechStart": self.speech_began,
            "userSpeechEnd": self.speech_ended,
            "contentStart": self.content_began,
            "textOutput": self.written,
            "toolUse": self.tool_used,
            "contentEnd": self.content_ended,
        }
        async for kind, body in link.events():
            if link is not self.current:
                continue  # let go: only heard out to its end
            if kind == "userSpeechStart":
                link.fresh = False
            elif link.fresh and kind in ("audioOutput", "toolUse", "textOutput"):
                # A new stream, told the conversation so far, tends to answer its last turn over again
                # (and to ask the expert again): until the user speaks, it has nothing to say.
                continue
            if kind in on:
                await on[kind](link, body)

    async def voiced(self, link: wire.Link, body: dict) -> None:
        """A piece of the model's voice: played, unless another voice reads for it or it is not to be heard."""
        if self.state["mute"] or self.tts:
            return
        self.state["speaking"] = True
        voice_pcm = base64.b64decode(body["content"])
        if self.faster:
            voice_pcm = self.faster.feed(voice_pcm)
        if voice_pcm:
            await self.play(voice_pcm)

    async def speech_began(self, link: wire.Link, body: dict) -> None:
        """The model takes someone to have begun speaking."""
        self.mark("the model heard speech begin")
        self.state["hearing"], self.gate["touched"] = True, time.monotonic()
        # The utterance is theirs whose microphone the stream was being played, whoever has it when it is written;
        # and a tape is played to a stream before its owner is given the floor (see ``call``).
        link.speaker = link.whose or self.floor["p"] or self.floor["was"]

    async def speech_ended(self, link: wire.Link, body: dict) -> None:
        """The model takes the utterance to be over: its answer is timed from here."""
        self.mark("the model heard speech end")
        self.state["heard"], self.state["hearing"], self.gate["touched"] = self.now(), False, time.monotonic()
        link.ended = time.monotonic()
        if self.gate.get("called"):
            print(f"  (the model took the utterance to be over {time.monotonic() - self.gate.pop('called'):.2f} s after its name was heard)", flush=True)
        who = link.speaker or self.floor["p"]
        if who:
            who.ear["ended"] = who.at()

    async def content_began(self, link: wire.Link, body: dict) -> None:
        """Whose words come next on this stream, and whether they are about to be said or have been."""
        link.role = body.get("role", "")
        link.stage = json.loads(body.get("additionalModelFields") or "{}").get("generationStage", "")
        if link.role == "ASSISTANT" and body.get("type") == "TEXT" and link.stage == "SPECULATIVE":
            self.state["mute"] = False  # a new thing to say: its text comes before its voice

    async def written(self, link: wire.Link, body: dict) -> None:
        """Text: what the model heard the user say, or what it is about to say itself."""
        text = body.get("content", "")
        if '"interrupted"' in text:
            await self.stopped()
        elif link.role == "USER" and self.watching["wrote"] and transcript.plain(text) == transcript.plain(self.watching["wrote"]):
            self.watching["wrote"] = ""  # what was written to it (oversee), not what anyone said
        elif link.role == "USER":
            if link.whose is not link.speaker and not self.state["hearing"] and time.monotonic() - link.ended > LATE:
                # Not the last of an utterance over long ago: the first of one whose beginning went unannounced,
                # as that of a tape played all at once may.
                link.speaker = link.whose
            await self.user_said(text, link.speaker)
        elif link.role == "ASSISTANT" and link.stage == "SPECULATIVE" and DATA.match(text):
            # Now and then the model, tired of waiting, makes up the tool's result and would read it out, brackets and all.
            self.state["mute"] = True
            print(f"  (not said: {text[:60]}…)", flush=True)
        elif link.role == "ASSISTANT" and link.stage == "SPECULATIVE":
            await self.about_to_say(text)

    async def user_said(self, text: str, who: Participant | None = None) -> None:
        """What the model heard said to it, in its own words for it; ``who``: whose utterance its stream took it to be."""
        if self.over and time.monotonic() < self.state["until"] and len(transcript.plain(text)) > 5:
            await self.hush()  # words, though not loud enough to have been taken for an interruption
        turn = self.note("user", text, who)
        self.state["turn"] = turn["id"]
        await self.avatar.heard()
        self.state["speaking"] = False
        print(f"user       <- {text}", flush=True)
        await self.room.send_json(
            {"type": "session.input_transcript.delta", "delta": text, "end_ms": max(self.state["heard"], 1), "turn": turn["id"], **self.named(turn)}
        )

    async def about_to_say(self, text: str) -> None:
        """What is about to be said; the same text comes again as FINAL once it has been."""
        cut = self.state["cut"]  # as of now: cut in on while the pages are being told, it is not to be read out after all
        said = self.note("assistant", text + " ")
        if self.state["opus"]:  # what was asked of the expert for it, and answered
            said.setdefault("asked", []).append({key: self.state["opus"][key] for key in ("question", "answer")})
            # which turn of the user's it was asked for, and which is the last now that its answer is told
            self.watching["told"] = (self.state["opus"]["after"], (self.log.last_user() or {"id": 0})["id"])
        if self.director:
            self.director.said(self.turns, self.state["turn"])
        self.watch_said()
        await self.avatar.said(text)
        self.gate["answered"] = True
        self.state["until"] = max(self.state["until"], time.monotonic() + 1.5)  # its voice is on the way: not a quiet moment
        wait = self.now() - self.state["heard"]
        label = "nova-sonic → opus" if self.state["opus"] else "nova-sonic"
        print(f"  {wait / 1000:5.2f} s  [{label}] {text}", flush=True)
        if self.state["opus"]:
            self.state["opus"] = False
            await self.room.send_json({"type": "opus"})
        # The wait is told as it was measured here. The page cannot work it out from the transcripts' times: the model's
        # hearing of an utterance may be written before it takes the utterance to be over, and then carries the time
        # the one before ended.
        await self.room.send_json({"type": "session.output_transcript.delta", "delta": text + " ", "start_ms": self.now(), "wait_ms": wait})
        if self.tts:
            self.state["speaking"] = True
            if cut == self.state["cut"]:
                self.lines.put_nowait((cut, text))

    async def tool_used(self, link: wire.Link, body: dict) -> None:
        """A tool called: to move, to step back, or (any other) to ask the expert, which takes its time beside the stream."""
        name = body.get("toolName")
        if name == character.NAME:
            await self.do_action(link, body)
        elif name == character.LOOK:
            # How things are with its body, which Haiku and its own life move too: told at once, as words it then knows.
            found = self.seen()
            print("  [look_around] " + found["様子"].replace("\n", " / "), flush=True)
            await link.send(*wire.tool_result(body["toolUseId"], found, "tool-" + uuid.uuid4().hex[:8]))
        elif name == prompts.LEAVE:
            await self.step_back(link, body)
        else:
            self.spawn(self.expert(body, link))

    async def do_action(self, link: wire.Link, body: dict) -> None:
        """The voice moves itself: done at once, and told so at once (with what else has happened to it), so that it need not wait to go on."""
        event = character.event(body.get("content"))
        if event:
            for key, named in (("do", "moved"), ("expression", "faced")):
                if key in event:
                    self.state[named] = self.state["turn"]  # of this, in this turn, Haiku has no say (directed)
            await self.moved(event, own=True)
        else:
            print(f"  (do_action with nothing to do: {body.get('content')})", flush=True)
        await link.send(*wire.tool_result(body["toolUseId"], self.seen(), "tool-" + uuid.uuid4().hex[:8]))

    async def step_back(self, link: wire.Link, body: dict) -> None:
        """The model takes the exchange to be over, or the words not to be for it: it hears no more until it is named again."""
        try:
            reason = json.loads(body.get("content") or "{}").get("reason", "")
        except ValueError:
            reason = ""
        if self.state["asking"] or self.state["opus"]:
            print(f"  (the model would step back, but an answer it asked for is still to be given: {reason})", flush=True)
        elif self.gate["open"] and not self.gate["answered"]:
            # Named, and it steps back without a word (going by how the talk before had ended): it is told to answer.
            print(f"  (the model would step back just after being named: told to answer instead: {reason})", flush=True)
            self.gate["answered"] = True
            await link.send(
                *wire.tool_result(
                    body["toolUseId"], {"error": "いま名前を呼ばれたところなので、下がれない。呼ばれたことに声で応える。"}, "tool-" + uuid.uuid4().hex[:8]
                )
            )
        elif self.gate["open"] and self.names:
            self.gate["open"], link.fresh = False, True  # and whatever it says after all goes unsaid
            self.shut()
            print(f"gate closed by the model {(self.now() - self.state['heard']) / 1000:.2f} s after the last words: {reason}", flush=True)
            self.tell(f"Nova Sonic が下がった（聞くだけに戻った）: {reason}")

    async def content_ended(self, link: wire.Link, body: dict) -> None:
        """The end of something said: cut short by the user, or the last of a voice that is being shortened."""
        if body.get("stopReason") == "INTERRUPTED" and not self.over:
            await self.hush()
        elif body.get("type") == "AUDIO" and self.faster:
            rest = self.faster.flush()
            if rest:
                await self.play(rest)

    async def pump(self, link: wire.Link) -> None:
        """Hear a stream out; if it ends while it is still the conversation's, say so."""
        reason: Exception | None = None
        try:
            await self.down(link)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001
            reason = error
        self.over_for(link, reason)

    async def switch(self, calm: bool = False, spare: bool = False) -> bool:
        """Go on in a new stream that has been told the conversation so far; the old one is let go.

        Opening one takes a second or so. ``calm``: if in that time the conversation has gone on,
        or the expert has been asked (whose answer only the stream that asked can be given),
        the new stream is given up, and False returned.
        """
        async with self.replacing:
            return await self._switch(calm, spare)

    async def _switch(self, calm: bool, spare: bool) -> bool:
        old = self.current
        history = self.to_tell()
        fresh = await self.connect(history, self.memory.text)
        if calm and (self.state["asking"] or self.state["opus"] or self.gate["opening"] or history != self.to_tell()):
            self.aside(fresh.close())
            return False
        try:
            if self.state["hearing"]:  # in the middle of a sentence: the new stream hears its beginning too
                fresh.fresh, fresh.whose, fresh.speaker, fresh.ended = False, old.whose, old.speaker, old.ended
                for frame in list(self.recent):
                    await fresh.send(wire.audio(frame))
        except BaseException:
            self.aside(fresh.close())  # never the conversation's: nobody else would close it
            raise
        self.current = fresh
        self.state["told"] = 0.0  # of what has happened to the creature, this one has been told nothing through a tool (seen)
        self.state["hearing"] = False
        unsaid, self.state["opus"] = self.state["opus"], False
        self.pumps[id(fresh)] = asyncio.ensure_future(self.pump(fresh))
        if unsaid:
            # Only the stream that asked can be given the answer, and say it: this one is put the question again.
            print("  (the answer the expert had given went with the stream that asked: brought to this one)", flush=True)
            self.spawn(self.bring(unsaid))
        if spare:
            print(f"  (a spare stream told {len(history)} turns is ready)", flush=True)
        else:
            print(
                f"sonic stream renewed at {int(time.monotonic() - self.began)} s, with {len(history)} turns{' and a summary' if self.memory.text else ''}",
                flush=True,
            )
            self.tell(f"接続をつなぎ直した（直近 {len(history)} 発言{'と要約' if self.memory.text else ''}を引き継ぎ）", "renew", done=True)
        self.aside(self.retire(old))
        return True

    async def call(self, p: Participant, start: float, end: float) -> None:
        """``p`` has named the model: it is given p's microphone from where that utterance began, and from then on.

        It can be told the talk so far only when a stream begins. If the current one was told all of it
        (a spare, opened in a pause), that one is used; otherwise a new one is opened now.
        """
        seen = self.gate["called"] = time.monotonic()
        try:
            async with self.replacing:
                self.log.close_open(of=p.id, at=start)  # the talk so far ends where this utterance begins
                self.log.close_open()
                history = self.to_tell()
                old, link = self.current, self.current
                ready = self.current.told == history and not self.pumps[id(self.current)].done()
                if not ready:
                    link = await self.connect(history, self.memory.text)
                opened = time.monotonic()
                try:
                    link.whose = p  # from here on, though the floor is p's only once the tape is caught up with
                    cursor, played = start - 0.3, 0
                    while True:  # what was said meanwhile too, until the tape has been caught up with
                        frames = [(at, frame) for at, frame in p.tape if at > cursor]
                        if not frames:
                            break
                        for at, frame in frames:
                            await link.send(wire.audio(frame))
                            cursor, played = at, played + 1
                    # Opening and playing took a moment, in which the one who called may have gone, or the meeting ended.
                    if p not in self.members:
                        raise RuntimeError(f"{p.name} は出ていった")
                    if not self.names:
                        raise RuntimeError("会議モードではなくなった")
                except BaseException:
                    if link is not old:
                        self.aside(link.close())  # never the conversation's: nobody else would close it
                    raise
                if link is not old:
                    self.current = link
                    self.state["told"] = 0.0
                    self.pumps[id(link)] = asyncio.ensure_future(self.pump(link))
                    self.aside(self.retire(old))
                link.fresh = False  # played all at once, the beginning of speech may go unannounced; but it is being spoken to
            self.give(p)
            self.gate["open"], self.gate["touched"], self.gate["answered"] = True, time.monotonic(), False
            print(
                f"gate opened{f' by {p.name}' if self.room.many else ''}: the name was heard {end - start:.1f} s into the utterance; "
                f"{'the spare stream was ready' if ready else f'a stream told {len(history)} turns was opened in {opened - seen:.2f} s'}; "
                f"{played / 50:.1f} s of the microphone played to it in {time.monotonic() - opened:.2f} s",
                flush=True,
            )
            self.tell(
                f"{f'{p.name} に' if self.room.many else ''}呼ばれたので Nova Sonic に聞かせている（{'予備の接続' if ready else f'接続に {opened - seen:.1f} 秒'}）"
            )
        except Exception as error:  # noqa: BLE001
            print(f"gate not opened: {error}", flush=True)
            self.tell(f"呼ばれたが、Nova Sonic に聞かせられなかった: {error}")
        finally:
            self.gate["opening"] = False

    def shut(self) -> None:
        """The gate has closed: what is heard from here on is the meeting's, not part of the exchange."""
        self.log.close_open()
        self.give(None)

    async def watch(self) -> None:
        """The gate closes when the exchange is over; and in a pause of the meeting, a stream that knows the talk so far is got ready."""
        while True:
            await asyncio.sleep(0.2)
            if not self.names:
                continue
            busy = self.state["asking"] or self.state["opus"] or self.state["hearing"]
            if self.gate["open"] and not busy and time.monotonic() - max(self.gate["touched"], self.state["until"]) > self.args.sonic_gate_linger:
                self.gate["open"] = False
                self.shut()
                print("gate closed", flush=True)
                self.tell("やりとりが終わったので、聞くだけに戻った")
            elif not self.gate["open"] and not self.gate["opening"] and not busy and self.args.sonic_gate_spare:
                quiet = all(p.at() - p.ear["reach"] > 1.5 and not p.ear["partial"] for p in self.members if p.ears)
                if quiet and self.current.told != self.to_tell():
                    try:
                        await self.switch(calm=True, spare=True)
                    except Exception as error:  # noqa: BLE001
                        print(f"  (no spare stream: {error})", flush=True)
                        await asyncio.sleep(5)

    async def retire(self, link: wire.Link) -> None:
        """Close a stream and hear it out: cancelled in the middle of a read, the HTTP client complains aloud."""
        await link.close()
        gone = self.pumps.pop(id(link), None)
        if gone:
            await asyncio.wait([gone], timeout=5)
            gone.cancel()
            await asyncio.gather(gone, return_exceptions=True)

    async def renew(self) -> None:
        """Before the model ends the stream, move to a new one, in a moment when nothing is going on."""
        every = float(os.environ.get("DUPLEX_SONIC_RENEW", RENEW))
        while True:
            await asyncio.sleep(every)
            patience = time.monotonic() + 60
            self.tell("接続のつなぎ直しを待っている（会話の切れ目で行う）", "renew")
            try:
                while True:
                    while time.monotonic() < patience and (
                        self.state["asking"] or self.state["opus"] or self.state["hearing"] or time.monotonic() < self.state["until"] + 0.5
                    ):
                        await asyncio.sleep(0.1)
                    if await self.switch(calm=time.monotonic() < patience):
                        break
                    print("  (the conversation went on while a new stream was being opened: trying again)", flush=True)
            except Exception as error:  # noqa: BLE001 - the old stream goes on for as long as it lasts
                print(f"sonic stream not renewed: {error}", flush=True)
                self.tell(f"つなぎ直せなかった（今の接続を使い続ける）: {error}", "renew", done=True)


def why(reason: BaseException | None) -> str:
    """How a stream ended, with the kind of error it was: the service's words alone do not say whose mistake it is."""
    return f"{type(reason).__name__}: {reason}" if reason else "closed by the model"


async def _whole(parts) -> str:
    return " ".join([part async for part in parts])
