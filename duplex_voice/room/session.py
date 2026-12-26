"""A room's conversation with the model, from its first page coming in to its last going out."""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from collections.abc import AsyncGenerator, Callable, Coroutine
from typing import Any

import aiohttp
import numpy as np

from .. import files, llm, pages, sandbox, transcript, voice
from ..live import VOICES as LIVE_VOICES
from ..live import Live
from ..nova import prompts, speech, wire
from ..nova.sonic import Sonic, why
from ..recognizers import TranscribeSession
from ..speaker import Brief, Listener, Speaker, Unsupported
from ..stretch import Stretch
from ..talk import Talk
from .asides import Asides, is_loud
from .opus import Unpacker
from .rooms import OPUS, ROOMS, Participant, Room

DIGEST, KEEP = 40, 20  # with more turns than DIGEST not yet summarized, all but the last KEEP are
RECENT = 10  # turns a page coming into a room is shown word for word; what came before, it is given as a summary

FRAME = 24000  # bytes of the voice in one message to the page: half a second

OUTSTANDING = 100  # units of the voice, and things said, kept waiting for a page to report having played them
GRACE = 20.0  # seconds a room is kept after its last page went away without saying goodbye, for it to come back
RELEASE = 1.5  # seconds of quiet after which, with several in a room and no meeting, whoever was speaking lets go of the model
LINGER = 4.0  # seconds without a word after an exchange in a meeting, after which the gate closes (if the model has not stepped back by itself)
TYPED = 4000  # characters one may write to the voice at a time (the page takes no more: Call.tsx)
TRAIL = 0.6  # seconds of quiet after which one's microphone is no longer passed on to the others: its voice, and not its silence


class Session:
    """A room's conversation with the model: what the pages send up, what the model tells of (it is the model's
    ``Listener``, speaker.py), and what is kept between."""

    def __init__(
        self,
        room: Room,
        asked: dict,
        args,
        tts,
        shelf: pages.Shelf | pages.S3Shelf,
        make: Callable[[Listener], Speaker] | None = None,
        store: files.Store | None = None,
    ) -> None:
        """``tts``: another voice that reads what Nova Sonic writes. ``make``: the engine, where it is neither Nova
        Sonic nor GPT-Live (the first pipeline, which the server puts together). ``store``: where the files attached
        to the conversation are kept (None: none can be attached). ``shelf``: where the conversations' pages are kept."""
        self.room, self.asked, self.args, self.tts = room, asked, args, tts
        # The engine, as the pages and the log are told of it.
        self.name = "パイプライン" if make else "GPT-Live" if self.args.live else "Nova Sonic"
        voices = LIVE_VOICES if self.args.live else wire.VOICES
        # With another voice (VOICEVOX) the model's own is thrown away, and what it writes is read out instead.
        self.voice_id: str
        self.clips_of: object  # what the holding words are kept under: the voice, and with VOICEVOX the words too
        if make:
            # The engine's own to settle: what the page asked for, or nothing (the engine has its own to fall back on).
            self.voice_id, self.speaker = str(self.asked.get("voice", "")), 0
            self.persona = (self.asked.get("persona") or "").strip()
            self.clips_of = None
        elif self.tts:
            self.voice_id, self.speaker = wire.VOICES[0][0], int(self.asked["voice"]) if str(self.asked.get("voice", "")).isdigit() else 3
            self.persona = (self.asked.get("persona") or "").strip() or self.args.persona or llm.DEFAULT_PERSONA
            self.holds = speech.HOLDS_NODA if "のだ" in self.persona else speech.HOLDS
            self.clips_of = ("voicevox", self.speaker, self.holds)
        else:
            self.voice_id, self.speaker = str(self.asked["voice"]) if self.asked.get("voice") in dict(voices) else voices[0][0], 0
            self.persona = (self.asked.get("persona") or "").strip() or self.args.persona or voice.PERSONA
            self.clips_of = self.voice_id
        # The names the model answers to in a meeting. Whether this is one is for whoever knows how many are in the
        # room: the page says so when the conversation starts, and may say otherwise at any time during it. (The
        # first time a second page comes in it is made one, where it was not: see ``admit``.)
        self.callable_by = (
            [transcript.plain(name) for name in (self.args.sonic_gate or "").split(",") if transcript.plain(name)]
            if self.args.sonic_transcribe and self.args.sonic
            else []
        )
        gated = self.asked.get("gate") if isinstance(self.asked.get("gate"), bool) else self.args.sonic_gate_start == "on"
        self.names = list(self.callable_by) if gated else []  # empty: everything said is for the model
        # The room's, not a page's: whoever comes in later is told how it is, whatever its own page had chosen.
        self.room.gate = bool(self.names) if self.callable_by else None

        self.members = self.room.members
        self.people: dict[str, Participant] = {}  # everyone who has been in the room, by id: their turns are closed on their own clocks
        self.floor: dict = {"p": None, "was": None}  # whose microphone the model hears now, and last
        self.asides = [Asides()]  # of whoever has the floor

        # What the conversation is, whoever talks (talk.py): the transcript, for Opus and for the next stream, and
        # what is kept of its older turns in fewer words; the creature in the pages' room, the same on every page.
        # Haiku moves it, on what the voice says; and Nova Sonic itself, through its tool: what it names in a turn is
        # its own, and Haiku adds what it left unnamed.
        digest_over, keep = (int(n) for n in os.environ.get("DUPLEX_SONIC_DIGEST", f"{DIGEST},{KEEP}").split(","))
        self.talk = Talk(
            self.room.send_json,
            shelf,
            digest=(digest_over, keep),
            clock=lambda who: self.people[who].at() if who in self.people else 0.0,
            turns=transcript.seeded(),
            many=lambda: self.room.many,
            tell=self.tell,
            since=lambda: f"{(self.now() - self.state['heard']) / 1000:5.2f} s",
            store=store,
            room=self.room.key,
            sandbox=sandbox.Sandbox() if store and sandbox.enabled() else None,
        )
        self.log, self.avatar, self.director = self.talk.log, self.talk.body, self.talk.director
        assert self.talk.memory
        self.memory = self.talk.memory

        # The model has no dial for how fast it speaks, and does not speed up when asked: its voice is shortened here.
        # (The pipeline's voice is made at the speed asked for.)
        self.faster = Stretch(self.args.speed) if self.args.speed and self.args.speed > 1.01 and not self.tts and not make else None
        self.state: dict[str, Any] = {
            "heard": 0,
            "speaking": False,
            "until": 0.0,
            "cut": 0,
        }
        self.lines: asyncio.Queue = asyncio.Queue()  # what the model wrote, to be read out by the other voice: (cut, text, unit)
        # The voice in units. An engine may name the unit each piece of voice belongs to (any value of its own). Each
        # unit is given a number here, the pages are sent a mark where it begins and where it ends, and they report
        # when they begin to play it and when they have played all of it (see play, played).
        self.playing_one = asyncio.Lock()
        self.unit: object = None  # the one being given now
        self.unit_ids = self.said_ids = 0
        self.wired: dict[object, int] = {}  # a unit -> the number the pages know it by
        self.units: dict[int, dict] = {}  # that number -> {key, started, over}, until it has been played
        self.lines_said: list[dict] = []  # what was about to be said, with the unit that carries it: {turn, text, unit}
        self.acked = False  # a page has said what it plays
        # A meeting: the model is given the microphone only from an utterance that names it; the ears hear everything.
        self.typing = asyncio.Lock()  # what people write is given to the engine one at a time, in the order it came
        self.gate: dict[str, Any] = {"open": not self.names, "opening": False, "touched": 0.0, "by": set()}  # by: who has named it in the exchange
        # Nova Sonic stops at any sound, and what it had begun to say is gone from its side: it is said to the end over
        # one's short sounds (asides), and put down for a sound that lasts. The other engines put their own voice down.
        self.over = bool(self.args.sonic)

        # A page that exchanges its voice with the engine by itself (WebRTC): its offer, and the engine's answer to it.
        self.offer: str | None = self.asked["sdp"] if isinstance(self.asked.get("sdp"), str) else None
        self.answer: str | None = None
        self.loose: set[asyncio.Future] = set()  # what is being done beside the conversation and outlives it (aside)
        self.working: set[asyncio.Future] = set()  # what is being done for the conversation, and ends with it (spawn)
        self.engine: Speaker = make(self) if make else Live(self, self.args) if self.args.live else Sonic(self, self.args)  # what talks
        # What the creature takes up by itself, the voice may say a word about (an engine that can).
        self.talk.noticed = lambda line: self.spawn(self.engine.happened(line))
        self.talk.reshaped = lambda: self.spawn(self.reshape())
        self.talk.reported = lambda text: self.spawn(self.engine.tell(f"体と場所を作る係から: {text}"))
        self.made = make is not None
        self.began = 0.0  # when the model was first listening
        self.marked: set[str] = set()  # the firsts already printed (mark)

    async def run(self) -> None:
        """From the first stream opening to the last page going out."""
        opening = time.monotonic()
        try:
            await self.engine.open()
        except Exception as error:  # noqa: BLE001 - not signed in, no access to the model, ...
            print(f"{self.name} session failed: {error}", flush=True)
            if ROOMS.get(self.room.key) is self.room:
                del ROOMS[self.room.key]
            while not self.room.inbox.empty():  # whoever has come meanwhile is told, and let go
                p, what = self.room.inbox.get_nowait()
                if what == "join" and not p.ws.closed:
                    await p.ws.send_json({"type": "error", "error": {"message": f"{self.name} を始められません: {error}"}})
                    await p.ws.close()
            return

        self.began = time.monotonic()

        print(f"  (the first stream opened in {self.began - opening:.2f} s)", flush=True)
        if self.args.sonic and self.clips_of not in speech.HOLD:
            speech.HOLD[self.clips_of] = []
            # Kept: a task nobody holds may be thrown away before it is done.
            speech.MAKING.append(
                asyncio.ensure_future(
                    speech.synthesize(self.tts, self.speaker, self.holds, speech.HOLD[self.clips_of]) if self.tts else speech.record(self.args, self.voice_id)
                )
            )
        model = "" if self.made else self.args.live_model if self.args.live else wire.MODEL
        print(f"{self.name} session  {model}  {f'VOICEVOX {self.speaker}' if self.tts else self.voice_id}  room {self.room.key}", flush=True)

        await self.talk.start()

        tasks: list[asyncio.Future] = [asyncio.ensure_future(work) for work in (self.up(), self.engine.failed(), self.tick())]
        if self.tts:
            tasks.append(asyncio.ensure_future(self.read()))
        if self.callable_by:
            tasks.append(asyncio.ensure_future(self.watch()))
        failure: BaseException | None = None
        try:
            # Until the room is empty, or the model cannot go on.
            done, _ = await asyncio.wait(tasks[:2], return_when=asyncio.FIRST_COMPLETED)
            failure = tasks[0].exception() if tasks[0] in done else tasks[1].exception() or tasks[1].result()
            if failure:
                print(f"{self.name} session ended: {why(failure)}", flush=True)
                await self.room.send_json({"type": "error", "error": {"message": f"{self.name} との接続が切れました: {failure}"}})
        finally:
            if ROOMS.get(self.room.key) is self.room:
                del ROOMS[self.room.key]  # whoever comes from now on begins another
            # The expert being asked, a gate being opened, a summary being written: none of it has anyone to be for now.
            # (The summaries are taken now: once whoever waits for one is cancelled, it is nobody's to find.)
            # And the model's streams are no longer kept going or renewed: one opened now would be nobody's.
            tasks += self.engine.tasks + list(self.working) + self.memory.pending()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.talk.close()
            await self.engine.close()
            if isinstance(self.talk.sandbox, sandbox.Sandbox):
                self.aside(self.talk.sandbox.close())  # its session at AWS is ended: nobody waits for that
            while not self.room.inbox.empty():  # whoever came in the meantime is in the room too, to be told it is over
                p, what = self.room.inbox.get_nowait()
                if what == "join":
                    self.members.append(p)
            for p in self.members:
                if p.ears:
                    await p.ears.close()
            seconds = int(time.monotonic() - self.began)
            print(f"{self.name} session closed: {seconds} s  room {self.room.key}", flush=True)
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

    async def reshape(self) -> None:
        """The page in the frame is another: what the voice is told of its body, and the tool it moves it by, are an
        engine's from its beginning, so it begins again, once nothing is going on (an answer of the expert's is given
        first; until then the voice is moved by its words alone). An engine that cannot is told."""
        shown = self.talk.body.page
        while self.talk.waiting or self.engine.busy or self.engine.hearing or self.playing(0.5):
            await asyncio.sleep(0.1)
            if self.talk.body.page is not shown:
                return  # another has been shown meanwhile, which has this done for itself
        try:
            await self.engine.renew()
        except Unsupported:
            await self.engine.tell(f"あなたの体と、いる場所が変わった。{shown.definition.describe}")
        except Exception as error:  # noqa: BLE001 - it goes on as it was, moved by its words
            print(f"  (the voice was not begun again for the page: {error})", flush=True)

    def unasked(self, on: bool = True) -> None:
        self.state["unasked"] = on

    @property
    def unprompted(self) -> bool:
        return bool(self.state.get("unasked"))

    def tell(self, text: str, key: str = "", done: bool = False) -> None:
        """What is going on behind the voice, for the page to show: with a key, something that takes a while, until done."""
        self.post({"type": "activity", "text": text, "key": key, "done": done})

    def named(self, turn: dict) -> dict:
        return {"name": turn["name"]} if self.room.many and turn.get("name") else {}

    def present(self) -> None:
        """The roster, to every page. Queued synchronously: rosters reach a page in the order the room changed, and one
        that gives a voice number to another person is queued before any frame of sound marked with that number."""
        self.room.put_json(self.roster())

    def roster(self) -> dict:
        return {
            "type": "room.members",
            "room": self.room.key,
            "members": [p.name for p in self.members],
            "floor": self.floor["p"].name if self.floor["p"] else None,
            "muted": [p.name for p in self.members if p.muted],
            # Who each one is, and what their voice is marked with for now, in the order of the names: a page
            # leaves a voice out by who it is, the number being the next one's once its owner has gone.
            "ids": [p.id for p in self.members],
            "voices": [p.number for p in self.members],
            "many": self.room.many,
        }

    def give(self, p: Participant | None) -> None:
        """The model hears ``p``'s microphone from now on (None: nobody's)."""
        if self.floor["p"] is p:
            return
        self.floor["p"] = p
        self.room.floor = p.name if p else None
        if p:
            self.floor["was"], p.quiet = p, 0.0
            self.engine.facing(p)
            self.asides[0] = Asides()
        if self.room.many:
            print(f"floor: {p.name if p else 'nobody'}", flush=True)
            self.present()

    @property
    def turns(self) -> list[dict]:
        return self.talk.turns

    def history_of(self, those: list[dict]) -> list[dict]:
        """Those turns as a new stream is told them, with what the creature took up after each; and, from the
        conversation's first turn, with what it took up before anything was said (later, the notes tell of that)."""
        events = self.talk.events()
        first = bool(those) and those[0] is self.turns[0]
        return transcript.history(those, events, events.get(None, []) if first else [], named=self.room.many)

    def to_tell(self) -> list[dict]:
        """What a new stream is told word for word: the turns after the notes."""
        return self.history_of(self.turns[self.memory.upto :])

    @property
    def sonic(self) -> Sonic:
        """The engine, where it is Nova Sonic: a meeting is that model's only."""
        assert isinstance(self.engine, Sonic)
        return self.engine

    # ---- what the model asks of the conversation it talks in (speaker.Listener)

    def brief(self) -> Brief:
        return Brief(
            self.persona,
            self.voice_id,
            many=self.room.many,
            meeting=self.names[0] if self.names else None,
            own_voice=not self.tts,
            backchannel=self.asked.get("backchannel") is not False,
            direct=self.offer,
        )

    def told(self) -> tuple[list[dict], str]:
        return self.to_tell(), self.memory.text

    def playing(self, margin: float = 0.0) -> bool:
        return not self.lines.empty() or time.monotonic() < self.state["until"] + margin

    @property
    def attending(self) -> bool:
        return self.gate["open"]

    @property
    def calling(self) -> bool:
        return self.gate["opening"]

    def whose(self) -> Participant | None:
        return self.floor["p"] or self.floor["was"]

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
            p.ears.on_result = lambda start, end, text, partial: self.by_ear(p, start, end, text, partial)
            whose = lambda: f"{p.name}'s " if self.room.many else ""  # noqa: E731 - asked when it happens: the room may have filled since
            p.ears.on_lost = lambda why: self.tell(f"{whose()}Transcribe was lost; connecting again ({why})")
            p.ears.on_back = lambda: self.tell(f"{whose()}Transcribe is connected again")
        # What is told to everyone from here on waits for this page until it has been given the talk so far (as it
        # stands at this moment): otherwise a turn being said just now would reach it twice, as it is said and in the past.
        p.held = []
        self.room.number(p)
        self.members.append(p)
        self.people[p.id] = p
        first = len(self.members) > 1 and not self.room.many
        if first:
            self.room.many = True  # from here on, who said what is kept; the model is told so when a stream next begins
            if self.args.live:  # which begins once: it is told now
                self.spawn(
                    self.engine.tell(
                        "Another person has come into the room. From here on there are several people to talk with. Who is speaking cannot be told from the audio."
                    )
                )
        # The last few turns word for word, and a summary of the rest: the same for whoever comes in, first time or back.
        # With them, in order, what was written in the chat and the files attached meanwhile.
        cut = max(0, len(self.turns) - RECENT)
        past = [
            {"role": t["role"], "text": t["text"].strip(), **({"id": t["id"]} if t.get("id") else {}), **self.named(t)} if "role" in t else t
            for t in self.talk.shown(self.turns[cut] if cut else None)
        ]
        print(f"room {self.room.key}: {p.name} came in ({len(self.members)} in the room)", flush=True)
        try:
            started = {"type": "session.started", "session": {"id": "sonic"}, "room": self.room.key, "name": p.name, "id": p.id, "gate": self.room.gate}
            if self.answer:  # for the page whose offer it answers: the first in
                started["sdp"], self.answer = self.answer, None
            await self.room.send_json(started, to=[p])
            await self.room.send_json(self.avatar.state(), to=[p])  # where the creature is now, walking or not
            if len(self.people) > 1:
                await self.room.send_json({"type": "room.history", "turns": past, "earlier": cut > 0}, to=[p])
        finally:
            await self.room.release(p)
        if len(self.people) > 1:
            if cut:
                self.spawn(self.catch_up(p, cut))
            self.tell(f"{p.name} came in (the voice and the persona stay as whoever began the room set them)")
        else:
            self.tell(f"Connected to {self.name}" + (" (Transcribe is listening too)" if self.args.sonic_transcribe else ""))
        if first and self.callable_by and not self.names:
            # The first time there are several: they have each other to talk to, and the model would answer everything
            # they say. Once: whoever switches it back means it, and it is theirs from then on.
            self.tell("Several people now: turning the meeting mode on (the switch turns it back at any time)")
            self.spawn(self.regate(True))
        if not p.number:
            self.unheard(p, "The room is full: the others do not hear your voice (they will once someone leaves)")
        self.present()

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
                    self.unheard(one, "The others hear your voice now")
        self.log.close_open(of=p.id)
        if self.floor["p"] is p:
            self.give(None)
        if p.ears:
            closing = asyncio.ensure_future(p.ears.close())
            closing.add_done_callback(lambda task: task.cancelled() or task.exception())
        print(f"room {self.room.key}: {p.name} left ({len(self.members)} in the room)", flush=True)
        if self.members:
            self.tell(f"{p.name} left")
            self.present()

    def now(self) -> int:
        return int((time.monotonic() - self.began) * 1000)

    async def play(self, pcm: bytes, unit: object = None) -> None:
        """The voice, to every page; and until when they will be playing it, as far as can be told from here.

        ``unit``: what it is a piece of. The pages are told where a unit begins, and say when they begin to play it
        and when they have played it (``played``)."""
        cut = self.state["cut"]
        async with self.playing_one:  # one piece at a time: the mark before it is its own, whatever else is played beside it
            if cut == self.state["cut"]:  # (not cut in on while it waited its turn)
                await self._play(pcm, unit, cut)

    async def _play(self, pcm: bytes, unit: object, cut: int) -> None:
        if unit != self.unit:
            self.unit = unit
            if unit is not None and unit not in self.wired:
                self.unit_ids += 1
                self.wired[unit] = self.unit_ids
                self.units[self.unit_ids] = {"key": unit, "started": False, "over": False}
                for old in list(self.units)[:-OUTSTANDING]:  # never said to have been played: not waited for for ever
                    gone = self.units.pop(old)
                    self.wired.pop(gone["key"], None)
                    if not gone["over"]:
                        self.engine.played(gone["key"], True)
            await self.room.send_json({"type": "voice.unit", "id": self.wired.get(unit, 0)})  # 0: of no unit
        self.state["until"] = max(time.monotonic() + 0.25, self.state["until"]) + len(pcm) / 48000
        for at in range(0, len(pcm), FRAME):  # a sentence in one frame is more than some carriers pass
            if cut != self.state["cut"]:
                return  # cut in on between two frames: the pages have dropped what they had, and get no more of it
            await self.room.send_bytes(pcm[at : at + FRAME])
            await asyncio.sleep(0)  # the pages' writers, and whoever cuts in, between two frames

    async def unit_over(self, unit: object) -> None:
        """All of ``unit`` has been given to the pages."""
        if unit in self.wired:
            await self.room.send_json({"type": "voice.unit", "id": self.wired[unit], "end": True})
        if unit == self.unit:
            self.unit = None

    def played(self, p: Participant, event: dict) -> None:
        """A page reports that it has begun to play a unit, or is done with it (``done``): it has played all of it, or,
        where it never said it began, has dropped it unplayed. With several pages, the first report of each kind for
        a unit is the one that counts; later ones are ignored."""
        number = event.get("id")
        unit = self.units.get(number) if isinstance(number, int) else None
        if unit is None or not isinstance(number, int):
            return
        if not self.acked:
            # The first report from any page. Of what was given before this unit nothing was reported (a script
            # standing in for a page may say nothing), so nothing is known of it either way: it stays as said.
            self.acked = True
            self.lines_said = [line for line in self.lines_said if self.wired.get(line["unit"], number) >= number]
        if event.get("done") is not True:
            if unit["started"]:
                return
            unit["started"] = True
            self.engine.played(unit["key"], False)
            if not unit["over"]:
                return  # (else: a page had dropped it, and another plays it after all. Nothing more is waited for.)
        elif not unit["over"]:
            unit["over"] = True
            self.engine.played(unit["key"], True)
        if not unit["started"]:
            return  # dropped unplayed by that page: another may still say it began it
        del self.units[number]
        self.wired.pop(unit["key"], None)
        self.lines_said = [line for line in self.lines_said if line["unit"] != unit["key"]]  # heard: no cut takes it back
        if not self.units and not self.lines_said and self.lines.empty():  # nothing more is on its way: not a guess any more
            self.state["until"] = min(self.state["until"], time.monotonic())

    def direct(self, answer: str) -> None:
        self.answer = answer

    async def hold_voice(self, on: bool) -> None:
        await self.room.send_json({"type": "pause" if on else "resume"})

    def unsaid(self) -> None:
        """What was about to be said and no page began to play, when the voice is cut in on, is taken out of the record.

        Only where the pages say what they play (a script standing in for a page may not; see ``played``), and only
        words whose voice is known (``saying``'s ``unit``)."""
        started = {unit["key"] for unit in self.units.values() if unit["started"]}
        for line in reversed(self.lines_said if self.acked else []):  # (those played to the end are no longer among them)
            turn, text = line["turn"], line["text"]
            if line["unit"] not in started and turn["text"].endswith(text):
                turn["text"] = turn["text"][: -len(text)]
                print(f"  (not heard, having been cut in on: taken out of the record: {text.strip()})", flush=True)
        self.lines_said = []
        self.units, self.wired, self.unit = {}, {}, None

    async def hush(self) -> None:
        """Someone has cut in: what is waiting to be played, or to be read out, is dropped, on every page."""
        self.unsaid()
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
            cut, text, unit = await self.lines.get()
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
                        await self.play(speech.pcm16(samples), unit)
                except Exception as error:  # noqa: BLE001
                    print(f"  (not read{' to the end' if began else ''}: {piece}: {error})", flush=True)
                    continue
                if cut != self.state["cut"]:
                    break
            else:
                await self.unit_over(unit)

    def note(self, role: str, text: str, who: Participant | None = None) -> dict:
        """A turn of the transcript, begun or gone on with. A user's is someone's: ``who``, or whoever the model is hearing (or heard last)."""
        return self.talk.note(role, text, (who or self.floor["p"] or self.floor["was"]) if role == "user" else None)

    def by_ear(self, p: Participant, start: float, end: float, text: str, partial: bool) -> None:
        """What ``p``'s ears made of a stretch of its microphone: it replaces the model's hearing of the turn of p's it falls in."""
        if not text.strip():
            return
        self.mark("Transcribe's first result")
        p.ear["reach"] = max(p.ear["reach"], end)
        called = p in self.members and any(name in transcript.plain(text) for name in self.names)  # not by the last words of one who has gone
        if called and (self.gate["open"] or self.gate["opening"]):
            self.gate["by"].add(p.id)
        elif called:
            self.gate["opening"], self.gate["by"] = True, {p.id}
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
        return self.talk.script({p.id: p.ear["partial"] for p in listening if p.ear["partial"]})

    async def catch_up(self, p: Participant, upto: int) -> None:
        """Tell a page that has come in what was said before what it was shown."""
        text = await self.memory.recalled(upto)
        if p in self.members:
            await self.room.send_json({"type": "room.summary", "text": text}, to=[p])

    async def up(self) -> None:
        """What the pages send, in the order it arrives: who comes and goes, their microphones, what they ask for.

        Returns when the room is empty: at once when the last one says goodbye, after GRACE when it just went away.
        """
        while True:
            try:
                # (A room whose page reaches the engine by itself is over with that page: another offer begins another.)
                grace = 0.0 if self.room.direct else GRACE
                p, message = await (asyncio.wait_for(self.room.inbox.get(), grace) if not self.members and self.people else self.room.inbox.get())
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
                if event.get("type") == "played":
                    self.played(p, event)
                if event.get("type") == "session.mute":
                    self.mute(p, event.get("on") is True)
                if event.get("type") == "session.packs" and event.get("on") is False:
                    self.unpacked(p)
                if event.get("type") == "chat.text":
                    self.spawn(self.typed(p, event.get("text")))
                if event.get("type") == "file.offer":
                    self.spawn(self.offered(p, event))
                if event.get("type") == "file.sent":
                    self.spawn(self.sent(p, event))
                if event.get("type") == "file.link":
                    self.linked(p, event)

    async def typed(self, p: Participant, text: object) -> None:
        """``p`` has written something in the chat: kept and shown at once as p's turn, and given to the model, which
        answers it aloud. In a meeting it is given what it would be given of the same said aloud: words that name it,
        and those of whoever has named it, until the exchange is over."""
        words = text.strip()[:TYPED] if isinstance(text, str) else ""
        if not words:
            return
        turn = self.talk.typed(words, p)  # (nothing is waited for before this: turns are kept in the order they came)
        print(f"typed      <- {f'{p.name}: ' if self.room.many else ''}{words}", flush=True)
        self.room.put_json({"type": "session.input_transcript.delta", "delta": words, "end_ms": max(self.now(), 1), "turn": turn["id"], **self.named(turn)})
        named = any(name in transcript.plain(words) for name in self.names)
        going = self.gate["open"] or self.gate["opening"]
        if self.names and not named and not (going and p.id in self.gate["by"]):
            turn["apart"] = True  # not for the model: nor is it to be put to it again (Transcript.last_user)
            return
        if named and going:
            self.gate["by"].add(p.id)  # before anything is waited for: what p writes next is part of it too
        self.state["heard"] = self.now()  # its answer is timed from here
        try:
            async with self.typing:
                while self.gate["opening"]:  # somebody is just being given the model
                    await asyncio.sleep(0.05)
                if self.names and not self.gate["open"]:
                    if not named:
                        raise RuntimeError("the exchange it was part of is over")
                    self.gate["opening"], self.gate["by"] = True, {p.id}
                    await self.call(p)
                    if not self.gate["open"]:
                        raise RuntimeError("the model could not be made to listen")
                if self.over and time.monotonic() < self.state["until"]:
                    await self.hush()  # as by words said over it
                self.state["speaking"] = False
                await self.engine.typed(words, p)
                self.gate["touched"] = time.monotonic()
        except Exception as error:  # noqa: BLE001 - told to whoever wrote it, and the conversation goes on
            print(f"  (what was typed was not given to the model: {error})", flush=True)
            await self.room.send_json({"type": "error", "error": {"message": f"書いた文を渡せませんでした: {error}"}}, to=[p])

    async def offered(self, p: Participant, event: dict) -> None:
        """``p``'s page has a file to attach: it is told where to send it, or why it is not taken."""
        ref = event.get("ref")
        try:
            if not self.talk.files:
                raise files.Refused("この会話にはファイルを添付できない")
            door = await self.talk.files.offer(event.get("name"), event.get("mime"), event.get("size"), p.name)
        except files.Refused as refused:
            self.room.put_json({"type": "file.refused", "ref": ref, "message": str(refused)}, to=[p])
            return
        self.room.put_json({"type": "file.upload", "ref": ref, **door}, to=[p])

    def linked(self, p: Participant, event: dict) -> None:
        """``p``'s page is to open a file: where it reads it, as of now (``url``; none: no such file, or no address
        could be made)."""
        try:
            url = self.talk.files.link(event.get("id")) if self.talk.files else None
        except Exception as error:  # noqa: BLE001 - the store could not sign one (its credentials, say)
            print(f"  (no address to read {event.get('id')!r} at: {error})", flush=True)
            url = None
        self.room.put_json({"type": "file.link", "ref": event.get("ref"), "id": event.get("id"), "url": url}, to=[p])

    async def sent(self, p: Participant, event: dict) -> None:
        """``p``'s page has sent the file it offered: it is in the conversation, and the voice is to know."""
        file = await self.talk.files.sent(event.get("id")) if self.talk.files else None
        if file is None:
            self.room.put_json({"type": "file.refused", "ref": event.get("ref"), "message": "ファイルが届かなかった"}, to=[p])
            return
        print(f"attached   <- {p.name}: {file.name} ({file.type}, {file.size} bytes)", flush=True)
        await self.engine.tell(f"{p.name} attached a file to the chat: {file.name}. Only the expert can read it.")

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
        self.present()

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
                await self.engine.hear(None)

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
                    await self.engine.hear(None)  # nothing of the meeting
                return
        else:
            if self.floor["p"] is None and (len(self.members) == 1 or loud):
                self.give(p)
                for frame in list(p.lately):  # the beginning of what it said, just before it was loud enough
                    await self.engine.hear(frame)
            p.lately.append(data)
            if self.floor["p"] is not p:
                if self.floor["p"] is None and pacer:
                    await self.engine.hear(None)
                return
            p.quiet = 0.0 if loud else p.quiet + len(data) / 48000
            if len(self.members) > 1 and p.quiet > RELEASE and not self.engine.hearing:
                self.give(None)  # after this frame
        playing = time.monotonic() < self.state["until"]
        self.asides[0].feed(data, playing)
        if self.asides[0].meant:
            # More than an aside: the voice is put down now, without waiting for the model to say it was cut in on.
            self.asides[0].meant = False
            if playing and self.over:
                await self.hush()
        await self.engine.hear(data)  # the model hears everything
        self.mark("the first frame to the model")

    async def regate(self, on: bool) -> None:
        """A meeting from here on (the model answers only when named), or a conversation with one person again."""
        if on == bool(self.names) or (on and not self.callable_by):
            if on and not self.callable_by:
                self.tell("The meeting mode cannot be turned on (the server has no name set for the voice to be called by)")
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
        self.tell("Meeting mode on (the voice answers only when called by name)" if on else "Back to one to one (the voice answers everything said)")
        try:
            await self.engine.renew()  # the instructions and the tools of a meeting are the model's from its beginning
        except Exception as error:  # noqa: BLE001
            print(f"  (no new stream for it: {error})", flush=True)

    # ---- what the model tells of (speaker.Listener)

    def speech(self, began: bool, who: Participant | None = None) -> None:
        """The model takes someone to have begun speaking, or the utterance to be over: its answer is timed from there."""
        self.mark(f"the model heard speech {'begin' if began else 'end'}")
        self.gate["touched"] = time.monotonic()
        if began:
            return
        self.state["heard"], self.state["unasked"] = self.now(), False
        if self.gate.get("called"):
            print(f"  (the model took the utterance to be over {time.monotonic() - self.gate.pop('called'):.2f} s after its name was heard)", flush=True)
        who = who or self.floor["p"]
        if who:
            who.ear["ended"] = who.at()

    async def heard(self, text: str, who: Participant | None = None) -> None:
        """What the model heard said to it, in its own words for it; ``who``: whose utterance it took it to be."""
        if self.over and time.monotonic() < self.state["until"] and len(transcript.plain(text)) > 5:
            await self.hush()  # words, though not loud enough to have been taken for an interruption
        turn = self.talk.heard(text, who or self.floor["p"] or self.floor["was"])
        self.state["speaking"] = False
        print(f"user       <- {text}", flush=True)
        await self.room.send_json(
            {"type": "session.input_transcript.delta", "delta": text, "end_ms": max(self.state["heard"], 1), "turn": turn["id"], **self.named(turn)}
        )

    async def saying(self, text: str, asked: dict | None = None, unit: object = None) -> None:
        """What is about to be said (``asked``: what was asked of the expert for it, and answered; ``unit``: the
        voice that carries it)."""
        cut = self.state["cut"]  # as of now: cut in on while the pages are being told, it is not to be read out after all
        said = self.talk.saying(text, end=" ", aside=self.unprompted)
        if self.tts and unit is None:
            self.said_ids += 1
            unit = ("read", self.said_ids)  # the other voice's reading of it
        if unit is not None:
            self.lines_said.append({"turn": said, "text": text + " ", "unit": unit})
            del self.lines_said[:-OUTSTANDING]
        if asked:
            said.setdefault("asked", []).append(asked)
        self.gate["answered"] = True
        self.state["until"] = max(self.state["until"], time.monotonic() + 1.5)  # its voice is on the way: not a quiet moment
        # (Nothing was waited for by what it says of its own accord.)
        wait = None if self.unprompted else self.now() - self.state["heard"]
        print(f"  {'     ' if wait is None else format(wait / 1000, '5.2f')} s  [{self.name}{' → opus' if asked else ''}] {text}", flush=True)
        if asked:
            await self.room.send_json({"type": "opus"})
        # The wait is told as it was measured here. The page cannot work it out from the transcripts' times: the model's
        # hearing of an utterance may be written before it takes the utterance to be over, and then carries the time
        # the one before ended.
        await self.room.send_json({"type": "session.output_transcript.delta", "delta": text + " ", "start_ms": self.now(), "wait_ms": wait})
        if self.tts:
            self.state["speaking"] = True
            if cut == self.state["cut"]:
                self.lines.put_nowait((cut, text, unit))

    async def voice(self, pcm: bytes, unit: object = None) -> None:
        """A piece of the model's voice: played, unless another voice reads for it."""
        if self.tts:
            return
        self.state["speaking"] = True
        if self.faster:
            pcm = self.faster.feed(pcm)
        if pcm:
            await self.play(pcm, unit)

    async def voice_over(self, unit: object = None) -> None:
        """The last of something said: what is left of a voice that is being shortened."""
        if self.tts:
            return  # the other voice's reading of it is the unit, and ends when that does (read)
        rest = self.faster.flush() if self.faster else b""
        if rest:
            await self.play(rest, unit)
        if unit is not None:
            await self.unit_over(unit)

    async def interrupted(self, ended: bool = False) -> bool:
        """The model has stopped at a sound from the user (``ended``: what it was saying has been cut short on its
        side). Whether what was waiting to be played has been dropped: asides talked over, it is played to the end."""
        if not ended:
            await self.stopped()
        elif not self.over:
            await self.hush()
        return not self.over

    async def called(self, name: str | None, content: object) -> dict | None:
        """A tool the model called that is done at once: the creature's, or (in a meeting) to step back."""
        if name == prompts.LEAVE:
            return await self.step_back(content)
        return await self.talk.used(name, content)

    async def step_back(self, content: object) -> dict | None:
        """The model takes the exchange to be over, or the words not to be for it: it hears no more until it is named again."""
        try:
            reason = json.loads(content if isinstance(content, str) and content else "{}").get("reason", "")
        except ValueError:
            reason = ""
        if self.talk.waiting or self.engine.busy or self.typing.locked():
            print(f"  (the model would step back, but an answer it asked for, or something typed, is still to be given: {reason})", flush=True)
        elif self.gate["open"] and not self.gate["answered"]:
            # Named, and it steps back without a word (going by how the talk before had ended): it is told to answer.
            print(f"  (the model would step back just after being named: told to answer instead: {reason})", flush=True)
            self.gate["answered"] = True
            return {"error": "Cannot step back: the name has just been called. Answer aloud to having been called."}
        elif self.gate["open"] and self.names:
            self.gate["open"] = False
            self.sonic.still()  # and whatever it says after all goes unsaid
            self.shut()
            print(f"gate closed by the model {(self.now() - self.state['heard']) / 1000:.2f} s after the last words: {reason}", flush=True)
            self.tell(f"Nova Sonic stepped back (only listening again): {reason}")
        return None

    async def think(self, question: str) -> AsyncGenerator[str]:
        """The expert's answer to what the model asked, from the transcript as it stands (both hearings of what was said)."""
        async for part in self.talk.think(question, self.tell, await self.script()):
            yield part

    async def hold(self) -> None:
        """The expert is being asked: a word to wait by, recorded beforehand in the model's voice, is played.

        The model does not say that it is looking, and telling it to (a note slipped into the conversation) made it
        invent notes and answers of its own."""
        clips = speech.HOLD.get(self.clips_of)
        if not clips or self.state["speaking"]:
            return
        # Never the one said last: the same words twice running sound like a machine.
        phrase, pcm = random.choice([clip for clip in clips if clip[0] != self.state.get("held")] or clips)
        self.state["held"] = phrase
        self.note("assistant", phrase + " ")
        wait = self.now() - self.state["heard"]
        print(f"  {wait / 1000:5.2f} s  [clip] {phrase}", flush=True)
        await self.room.send_json({"type": "session.output_transcript.delta", "delta": phrase + " ", "start_ms": self.now(), "wait_ms": wait})
        await self.play(pcm if self.tts else speech.paced(pcm, self.args.speed))

    async def call(self, p: Participant, start: float | None = None, end: float = 0.0) -> None:
        """``p`` has named the model: it is given p's microphone from where that utterance began, and from then on.
        (Muted, it is not given. No ``start``: named in writing, and nothing said before is played to it.)"""
        seen = time.monotonic()
        if start is not None:
            self.gate["called"] = seen

        def before() -> None:
            if start is not None:
                self.log.close_open(of=p.id, at=start)  # the talk so far ends where this utterance begins
            self.log.close_open()

        def tape(after: float) -> list[tuple[float, bytes]]:
            return [] if start is None else [(at, frame) for at, frame in p.tape if at > after]

        def there() -> None:  # the one who called may have gone meanwhile, or the meeting ended
            if p not in self.members:
                raise RuntimeError(f"{p.name} has left")
            if not self.names:
                raise RuntimeError("the meeting mode is off")

        try:
            ready, told, opened, played = await self.sonic.address(p, before, tape, (start or 0.0) - 0.3, there)
            if not p.muted:  # (it may have been, meanwhile)
                self.give(p)
            self.gate["open"], self.gate["touched"], self.gate["answered"] = True, time.monotonic(), False
            print(
                f"gate opened{f' by {p.name}' if self.room.many else ''}: {'the name was typed' if start is None else f'the name was heard {end - start:.1f} s into the utterance'}; "
                f"{'the spare stream was ready' if ready else f'a stream told {told} turns was opened in {opened - seen:.2f} s'}; "
                f"{played / 50:.1f} s of the microphone played to it in {time.monotonic() - opened:.2f} s",
                flush=True,
            )
            self.tell(
                f"Called{f' by {p.name}' if self.room.many else ''}: Nova Sonic is listening ({'the spare stream' if ready else f'a stream opened in {opened - seen:.1f} s'})"
            )
        except Exception as error:  # noqa: BLE001
            print(f"gate not opened: {error}", flush=True)
            self.tell(f"Called, but Nova Sonic could not be made to listen: {error}")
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
            busy = self.talk.waiting or self.engine.busy or self.engine.hearing or self.typing.locked()
            if self.gate["open"] and not busy and time.monotonic() - max(self.gate["touched"], self.state["until"]) > LINGER:
                self.gate["open"] = False
                self.shut()
                print("gate closed", flush=True)
                self.tell("The exchange is over: only listening again")
            elif not self.gate["open"] and not self.gate["opening"] and not busy:
                quiet = all(p.at() - p.ear["reach"] > 1.5 and not p.ear["partial"] for p in self.members if p.ears)
                if quiet:
                    try:
                        await self.sonic.spare()
                    except Exception as error:  # noqa: BLE001
                        print(f"  (no spare stream: {error})", flush=True)
                        await asyncio.sleep(5)
