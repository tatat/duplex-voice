"""A room: one conversation with the model, and the pages in it."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any

from aiohttp import web

from ..recognizers import TranscribeSession
from .opus import Unpacker

TAPE = 15.0  # seconds of the microphone kept, to be played to the model from where an utterance that names it began
# What may wait to be written to one page, in bytes: some three minutes of the voice. An answer read out arrives in
# seconds and is played for a minute, so much may wait for a page that is keeping up; more than this, and it is not.
WAITING = 8 * 1024 * 1024
# What of the others' voices may wait to be written to one page, in frames (20 ms each): half a second. They are heard
# as they are said or not at all: to a page that is behind by more than this, what is said meanwhile is not sent.
BEHIND = 25
BEFORE = 4  # frames of a microphone from just before its voice was loud, passed on with it: a first sound is not cut off
SAMPLES, OPUS = 0, 1  # how a frame of somebody's voice is sent: as 16-bit samples, or as the Opus packet its page made of it


class Heard(bytes):
    """A frame of somebody's microphone on its way to another page: whose it is (a byte), how it is sent (a byte:
    SAMPLES or OPUS), and the frame."""


class Participant:
    """One page in a room: its microphone, its own ears, and a share of the voice; and, where it asks, the others' voices.

    What the room tells it is written by a task of its own, in the order it was told (``send``): the room never waits
    for a page's socket, so one that is slow holds up nobody else. One that does not keep up at all is cut off
    (``cut``: what ends its connection without waiting for it).
    """

    def __init__(self, ws: web.WebSocketResponse, name: str, cut: Callable[[], None] | None = None) -> None:
        self.ws, self.name, self.cut = ws, name, cut
        self.outbox: deque[str | bytes | None] = deque()  # None: and then its socket is closed
        self.waiting = 0  # how much is in the outbox, or being written
        self.more = asyncio.Event()
        self.writer: asyncio.Task | None = None
        self.leaving = self.lost = False  # told to go once it has been written everything; cut off
        self.id = uuid.uuid4().hex[:8]
        self.ears: TranscribeSession | None = None
        # While it is coming in: what the room is told meanwhile, kept until it has been given the talk so far. None: nothing held.
        self.held: list[str | bytes] | None = None
        self.ear: dict[str, Any] = {"partial": None, "reach": 0.0, "ended": 0.0}  # in its ears' stream time
        self.tape: deque[tuple[float, bytes]] = deque(maxlen=int(TAPE * 50))  # (its ears' time, a frame of its microphone)
        self.lately: deque[bytes] = deque(maxlen=15)  # its microphone's last 0.3 s
        self.quiet = 0.0  # seconds since its voice was last loud
        self.muted = False  # it sends no microphone for now, and says so: nothing is waited for from it
        # The others' voices: whether this page hears them (then every frame it is sent says first whose it is: 0, the
        # model's), and the number its own is known to the others by (0: not passed on).
        self.voices, self.number = False, 0
        # Opus: whether this page takes the others' voices so (it can unpack them), and whether it sends its own
        # microphone so (then it is unpacked here, for the model and its ears: ``unpacker``, once there is a packet).
        self.opus = self.packs = False
        # It is no person's page but a second input that one of the pages brings in beside its microphone (the other end
        # of a call, another microphone): it is heard as anybody is, and is told nothing of the conversation (its page
        # is, on its own connection).
        self.extra = False
        self.unpacker: Unpacker | None = None
        self.behind = 0  # how many frames of the others' voices are waiting to be written to it
        self.before: deque[bytes] = deque(maxlen=BEFORE)  # its microphone just now, while it is not being passed on
        self.packed: deque[bytes] = deque(maxlen=BEFORE)  # and the same as its page packed it, where it did
        # How much of its microphone (in bytes) since its voice was last loud, for those who hear it (``quiet`` is the model's).
        self.still: float = float("inf")

    def send(self, data: str | bytes) -> None:
        """To be written to the page, after what is already waiting."""
        if self.leaving or self.lost or self.ws.closed:
            return
        if isinstance(data, Heard):
            if self.behind >= BEHIND:
                return  # it would be heard late
            self.behind += 1
        self.waiting += len(data)
        if self.waiting > WAITING:
            self.lose()
        else:
            self._put(data)

    def forget_voice(self) -> None:
        """The model's voice not yet written is not to be played after all: it is not written. (The others' voices are.)"""
        kept = [data for data in self.outbox if not isinstance(data, bytes) or isinstance(data, Heard)]
        self.waiting -= sum(len(data) for data in self.outbox if isinstance(data, bytes) and not isinstance(data, Heard))
        self.outbox = deque(kept)

    def leave(self) -> None:
        """Its socket is closed, once what is waiting has been written."""
        if not (self.leaving or self.lost):
            self.leaving = True
            self._put(None)

    def _put(self, data: str | bytes | None) -> None:
        self.outbox.append(data)
        self.more.set()
        if self.writer is None:
            self.writer = asyncio.ensure_future(self._write())

    def lose(self) -> None:
        """It is not taking what it is sent: nothing more is kept for it, and its connection is ended."""
        self.lost = True
        self.outbox.clear()
        print(f"{self.name} is cut off: more than {WAITING >> 20} MB waited to be written to its page", flush=True)
        if self.writer:
            self.writer.cancel()  # in the middle of a write that is not getting through
        if self.cut:
            self.cut()

    async def _write(self) -> None:
        try:
            while True:
                await self.more.wait()
                self.more.clear()
                while self.outbox:
                    data = self.outbox.popleft()
                    if data is None:
                        await self.ws.close()
                        return
                    await (self.ws.send_bytes(data) if isinstance(data, bytes) else self.ws.send_str(data))
                    self.waiting -= len(data)
                    if isinstance(data, Heard):
                        self.behind -= 1
        except Exception:  # noqa: BLE001 - gone meanwhile: its socket's end is heard elsewhere
            self.outbox.clear()

    async def written(self, within: float | None = None) -> None:
        """Until its writer has nothing more to do (it was told to leave, or is gone), or for ``within`` seconds; then it is stopped."""
        if self.writer:
            await asyncio.wait([self.writer], timeout=within)
            self.writer.cancel()
            await asyncio.gather(self.writer, return_exceptions=True)

    def at(self) -> float:
        """Where its ears are, in their own time: the clock its turns are closed on (no two are compared across people)."""
        return self.ears.fed if self.ears else 0.0


class Room:
    """A conversation, and the pages in it. The first page's settings are the room's."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.members: list[Participant] = []
        self.inbox: asyncio.Queue = asyncio.Queue()  # (a participant, "join" | a message of its socket | None: gone)
        self.task: asyncio.Future | None = None
        self.many = False  # whether more than one has ever been in it: then who said what is kept
        self.count = 0
        self.floor: str | None = None  # whose microphone the model hears, by name
        self.gate: bool | None = None  # whether it is a meeting now (the model answers when named); None: it cannot be one
        # Its one page exchanges its voice with the engine by itself (WebRTC): nobody else can come in, having no way to hear it.
        self.direct = False

    def pages(self) -> list[Participant]:
        """The people in it: everyone but the pages' second inputs."""
        return [one for one in self.members if not one.extra]

    async def send_json(self, data: dict, to: list[Participant] | None = None) -> None:
        """To everyone in the room (but the pages' second inputs), or to those named (who get it at once, held or not).

        Nothing is waited for here (nor in ``send_bytes`` and ``release``): each page is written to by its own task."""
        self.put_json(data, to)

    def put_json(self, data: dict, to: list[Participant] | None = None) -> None:
        """``send_json``, synchronously: queued for each page before this returns."""
        text = json.dumps(data)
        for one in self.pages() if to is None else list(to):
            if data.get("type") == "clear":  # what waits to be played is dropped: so is what waits to be sent
                one.forget_voice()
            if to is None and one.held is not None:
                one.held.append(text)
            else:
                one.send(text)

    async def send_bytes(self, data: bytes) -> None:
        """The model's voice, to everyone."""
        for one in self.pages():
            mine = b"\0" + data if one.voices else data
            if one.held is not None:
                one.held.append(mine)
            else:
                one.send(mine)

    def pass_on(self, speaker: Participant, frame: bytes, how: int = SAMPLES) -> None:
        """A frame of ``speaker``'s microphone, to the other pages that hear the others: as samples, or (``how``) as
        its page packed it. Each page gets one of the two: the packet if it takes them and the speaker's page makes
        them, the samples otherwise.

        Not to one that is still coming in: what it would be kept would be heard late."""
        if not speaker.number:
            return
        for one in self.pages():
            if one is not speaker and one.voices and one.held is None and how == (OPUS if one.opus and speaker.packs else SAMPLES):
                one.send(Heard(bytes([speaker.number, how]) + frame))

    def number(self, one: Participant) -> None:
        """``one`` is given a number its voice is known by, that nobody in the room has.

        0 when 255 have one: nobody hears it, until somebody goes and it is given theirs (``Session.leave``)."""
        taken = {other.number for other in self.members if other is not one}
        one.number = next((n for n in range(1, 256) if n not in taken), 0)

    async def release(self, one: Participant) -> None:
        """``one`` has been given the talk so far: what was held for it meanwhile, in order, and from here on everything as it comes."""
        for data in one.held or []:
            one.send(data)
        one.held = None


ROOMS: dict[str, Room] = {}


def room_now(key: str) -> dict:
    """Who is in a room, for a page that has not come in yet: ``{"members": [names], "floor": name or None, "muted": [names]}``, and
    ``"gate"``, whether it is a meeting, where a conversation is going on that says so."""
    room = ROOMS.get(key)
    if room is None or room.task is None or room.task.done():
        return {"members": [], "floor": None, "muted": []}
    present = {"members": [p.name for p in room.members], "floor": room.floor, "muted": [p.name for p in room.members if p.muted]}
    return {**present, **({} if room.gate is None else {"gate": room.gate})}


def room_key(asked: str | None) -> str:
    """A room's name as a page may give it: letters, digits, - and _, 64 at most."""
    return re.sub(r"[^A-Za-z0-9_-]", "", str(asked or ""))[:64]
