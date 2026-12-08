"""A room: one conversation with the model, and the pages in it."""

from __future__ import annotations

import asyncio
import contextlib
import re
import uuid
from collections import deque
from typing import Any

from aiohttp import web

from ..recognizers import TranscribeSession

TAPE = 15.0  # seconds of the microphone kept, to be played to the model from where an utterance that names it began


class Participant:
    """One page in a room: its microphone, its own ears, and a share of the voice."""

    def __init__(self, ws: web.WebSocketResponse, name: str) -> None:
        self.ws, self.name = ws, name
        self.id = uuid.uuid4().hex[:8]
        self.ears: TranscribeSession | None = None
        # While it is coming in: what the room is told meanwhile, kept until it has been given the talk so far. None: nothing held.
        self.held: list[dict | bytes] | None = None
        self.ear: dict[str, Any] = {"partial": None, "reach": 0.0, "ended": 0.0}  # in its ears' stream time
        self.tape: deque[tuple[float, bytes]] = deque(maxlen=int(TAPE * 50))  # (its ears' time, a frame of its microphone)
        self.lately: deque[bytes] = deque(maxlen=15)  # its microphone's last 0.3 s
        self.quiet = 0.0  # seconds since its voice was last loud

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

    async def send_json(self, data: dict, to: list[Participant] | None = None) -> None:
        """To everyone in the room, or to those named (who get it at once, held or not)."""
        for one in list(self.members if to is None else to):
            if to is None and one.held is not None:
                one.held.append(data)
            else:
                await self._send(one, data)

    async def send_bytes(self, data: bytes) -> None:
        for one in list(self.members):
            if one.held is not None:
                one.held.append(data)
            else:
                await self._send(one, data)

    async def release(self, one: Participant) -> None:
        """``one`` has been given the talk so far: what was held for it meanwhile, in order, and from here on everything as it comes."""
        while one.held:
            await self._send(one, one.held.pop(0))
        one.held = None

    @staticmethod
    async def _send(one: Participant, data: dict | bytes) -> None:
        if not one.ws.closed:
            with contextlib.suppress(Exception):  # gone meanwhile: its socket's end is heard elsewhere
                await (one.ws.send_bytes(data) if isinstance(data, bytes) else one.ws.send_json(data))


ROOMS: dict[str, Room] = {}


def room_now(key: str) -> dict:
    """Who is in a room, for a page that has not come in yet: ``{"members": [names], "floor": name or None}``, and
    ``"gate"``, whether it is a meeting, where a conversation is going on that says so."""
    room = ROOMS.get(key)
    if room is None or room.task is None or room.task.done():
        return {"members": [], "floor": None}
    return {"members": [p.name for p in room.members], "floor": room.floor, **({} if room.gate is None else {"gate": room.gate})}


def room_key(asked: str | None) -> str:
    """A room's name as a page may give it: letters, digits, - and _, 64 at most."""
    return re.sub(r"[^A-Za-z0-9_-]", "", str(asked or ""))[:64]
