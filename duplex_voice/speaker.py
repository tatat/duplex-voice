"""The interface between a conversation and the engine that talks in it.

An engine (``Speaker``) is given the microphone and reports what happens to the conversation (``Listener``): what it
heard, what it is about to say, its voice, the tools it calls, the questions it has for the expert. The conversation
keeps the record, moves the creature, asks the expert and talks to the pages.

The interface asks for what an engine does at its best. An engine that cannot do something as it is asked does it
another way inside itself and logs that it did; one that cannot do it in any way raises ``Unsupported`` from
``open``, before the conversation begins.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Coroutine
from dataclasses import dataclass
from typing import Any, Protocol

from .talk import Talk


class Unsupported(Exception):
    """The conversation asks for something the engine cannot do in any way. Raised by ``Speaker.open``."""


@dataclass
class Brief:
    """Who the voice is. Read by an engine each time it begins (Nova Sonic: at every stream)."""

    persona: str
    voice: str
    many: bool  # several people are in the room: the record says who said what
    meeting: str | None  # a meeting: the name the voice answers to, and it is spoken to only when named
    own_voice: bool  # the engine's voice is played (False: another voice reads what it writes)
    backchannel: bool  # short sounds of listening while someone speaks are wanted (of an engine that makes them itself)
    # The page exchanges its voice with the engine by itself (WebRTC): its offer (SDP). The engine is given no
    # microphone and gives no voice, and answers the offer through ``Listener.direct``. None: through the conversation.
    direct: str | None


class Listener(Protocol):
    """The conversation, as an engine sees it."""

    talk: Talk  # the record of the conversation, the creature, the expert

    # ---- reported by the engine

    def speech(self, began: bool, who: Any = None) -> None:
        """Someone began speaking, or stopped (``who``: whose utterance it was)."""

    async def heard(self, text: str, who: Any = None) -> None:
        """Words the engine heard."""

    async def saying(self, text: str, asked: dict | None = None, unit: object = None) -> None:
        """Words the engine is about to say (``asked``: the question the expert answered for them, and the answer;
        ``unit``: the piece of voice that carries them, where the engine knows which: words whose voice no page began
        to play before it was cut in on are taken out of the record)."""

    async def voice(self, pcm: bytes, unit: object = None) -> None:
        """A piece of the engine's voice (16-bit, 24 kHz). ``unit``: any value the engine chooses to name what this is
        a piece of. For each unit the engine gets ``Speaker.played(unit, False)`` when a page begins to play it, and
        ``Speaker.played(unit, True)`` when the pages are done with it; none of either after the voice is dropped
        (``interrupted``)."""

    async def voice_over(self, unit: object = None) -> None:
        """The voice of one thing said (``unit``) has all been given."""

    def direct(self, answer: str) -> None:
        """The engine's answer (SDP) to the page's offer (``Brief.direct``), for the page."""

    async def hold_voice(self, on: bool) -> None:
        """The pages stop playing what they have of the voice, keeping it (``on``), or go on with it."""

    async def interrupted(self, ended: bool = False) -> bool:
        """The engine stopped at a sound from the user (``ended``: what it was saying was cut short on its side).
        Returns whether the conversation dropped what was waiting to be played."""

    async def called(self, name: str | None, content: object) -> dict | None:
        """The engine called a tool. Returns its result, or None if the conversation has no such tool."""

    def think(self, question: str) -> AsyncGenerator[str]:
        """The expert's answer to ``question``, a part at a time."""

    def unasked(self, on: bool = True) -> None:
        """What the engine says next is said of its own accord, not in answer to anyone: no wait is counted for it.
        Until a person's utterance is next over, or the engine is put a question some other way (``on`` false)."""

    @property
    def unprompted(self) -> bool:
        """What the engine says now is said of its own accord (``unasked``)."""

    async def hold(self) -> None:
        """The expert is being asked and the engine says nothing meanwhile: the conversation plays a holding phrase."""

    def tell(self, text: str, key: str = "", done: bool = False) -> None:
        """A line for the pages' activity log."""

    # ---- asked by the engine

    def brief(self) -> Brief:
        """Who the voice is, now."""

    def told(self) -> tuple[list[dict], str]:
        """What an engine beginning now is given of the conversation: the latest turns, and a summary of those before."""

    def playing(self, margin: float = 0.0) -> bool:
        """The voice is being played, is about to be, or was until ``margin`` seconds ago."""

    @property
    def attending(self) -> bool:
        """What is said is for the engine (in a meeting: only from when it is named until the exchange is over)."""

    @property
    def calling(self) -> bool:
        """The engine is being brought into a meeting right now."""

    def whose(self) -> Any:
        """Whose microphone the engine is given now, or was given last."""

    def spawn(self, work: Coroutine) -> Any:
        """Run ``work`` beside the conversation; it is cancelled when the conversation ends."""

    def aside(self, work: Coroutine) -> None:
        """Run ``work`` beside the conversation; it is left to finish when the conversation ends."""


class Speaker(Protocol):
    """An engine that talks: given the microphone, it reports to its ``Listener``."""

    @property
    def hearing(self) -> bool:
        """Someone is speaking, as the engine takes it: not a moment to give it another's microphone."""

    @property
    def tasks(self) -> list[asyncio.Future]:
        """What it has running of its own: cancelled with the conversation's own work when that ends."""

    @property
    def busy(self) -> bool:
        """The engine has been given something it has not said yet (an answer of the expert's): not a moment to cut across."""

    async def open(self) -> None:
        """Begin: the engine reads ``Listener.brief`` and ``Listener.told``, and listens. Raises ``Unsupported``."""

    def facing(self, who: Any) -> None:
        """From now on the microphone given is ``who``'s."""

    async def hear(self, pcm: bytes | None) -> None:
        """A frame of the microphone (16-bit, 24 kHz). None: nobody is being heard, for a frame's length."""

    def played(self, unit: object, done: bool) -> None:
        """A page has begun to play ``unit`` of the voice (``Listener.voice``); or (``done``) a page is done with it:
        it has played it to its end, or has dropped it unplayed. Each is said once for a unit; where one page dropped
        it and another plays it, that it was begun is said after that it was done with."""

    async def tell(self, text: str) -> None:
        """Something for the engine to know, which it is not to answer aloud.

        It may come to know it later than now (Nova Sonic: with the result of the next tool it calls). What has not
        been delivered when the conversation closes is dropped."""

    async def typed(self, text: str, who: Any) -> None:
        """``who`` has written this to the engine in the chat: it is answered aloud, as what is said is. (The
        conversation has it in its record already: the engine does not report it as heard.) Returns once it has been
        given, and is
        not called again before that; raises if it could not be."""

    async def happened(self, text: str) -> None:
        """Something has just happened in the room, which the engine may say a word about, as one who notices it.

        Of this moment only: an engine that cannot be told now, or cannot be told without a way of its own to speak
        of it, lets it go by."""

    async def renew(self) -> None:
        """``Listener.brief`` has changed: begin again with it, keeping the conversation."""

    async def close(self) -> None:
        """End: nothing more is heard or said."""

    async def failed(self) -> BaseException:
        """Returns when the engine cannot go on, with the reason."""
