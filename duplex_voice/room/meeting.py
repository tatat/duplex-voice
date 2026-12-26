"""A meeting: the model hears only whoever names it, until that exchange is over."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

from .. import transcript
from ..nova.sonic import Sonic
from .playback import Playback
from .rooms import Participant, Room

LINGER = 4.0  # seconds without a word after an exchange in a meeting, after which the gate closes (if the model has not stepped back by itself)


@dataclass
class Gate:
    """Between the microphones and the model."""

    open: bool  # the model is given what is said (always, where this is no meeting)
    opening: bool = False  # it is just being given somebody's microphone
    by: set[str] = field(default_factory=set)  # who has named it in the exchange
    touched: float = 0.0  # when something was last said in the exchange
    called: float | None = None  # when its name was heard, until the utterance is over
    answered: bool = True  # it has said something since it was named


class Meeting:
    """Whether a room's conversation is a meeting, and who has the model's ear in it.

    The model is given the microphone only from an utterance that names it; the ears hear everything. The conversation
    has one of these whether it is a meeting or not: it can be made one, and a talk again, at any time (``switch``).
    A meeting is Nova Sonic's only.
    """

    def __init__(
        self,
        room: Room,
        names: list[str],
        on: bool,
        *,
        log: transcript.Transcript,
        playback: Playback,
        sonic: Callable[[], Sonic],
        give: Callable[[Participant | None], None],
        busy: Callable[[], bool],
        since: Callable[[], float],
        tell: Callable[[str], None],
        spawn: Callable[[Coroutine], Any],
    ) -> None:
        """``names``: what the model answers to (none: there can be no meeting here). ``on``: it begins as one.
        ``sonic``: the engine. ``give``: has the model hear somebody's microphone, or nobody's. ``busy``: something the
        model was asked is still to be answered. ``since``: seconds since the last words heard, for the log. ``tell``:
        a line for the pages' activity log. ``spawn``: runs something beside the conversation."""
        self.room, self.callable_by, self.log, self.playback = room, names, log, playback
        self.sonic, self.give, self.busy, self.since, self.tell, self.spawn = sonic, give, busy, since, tell, spawn
        self.names = list(names) if on else []  # empty: everything said is for the model
        self.gate = Gate(open=not self.names)
        # The room's, not a page's: whoever comes in later is told how it is, whatever its own page had chosen.
        self.room.gate = self.on if names else None

    @property
    def on(self) -> bool:
        return bool(self.names)

    @property
    def name(self) -> str | None:
        """What the model is called by, in a meeting."""
        return self.names[0] if self.names else None

    def named(self, text: str) -> bool:
        """Whether ``text`` names the model (in a meeting)."""
        return any(name in transcript.plain(text) for name in self.names)

    def heard(self, p: Participant, start: float, end: float, text: str) -> None:
        """What ``p``'s ears made of a stretch of its microphone: where it names the model, the model is to hear p."""
        if p not in self.room.members or not self.named(text):  # not by the last words of one who has gone
            return
        if self.gate.open or self.gate.opening:
            self.gate.by.add(p.id)
        else:
            self.gate.opening, self.gate.by = True, {p.id}
            self.spawn(self.call(p, start, end))

    def concerns(self, p: Participant, named: bool) -> bool:
        """Whether what ``p`` has written is for the model: it names it (``named``), or p has named it in the exchange
        that is going on."""
        going = self.gate.open or self.gate.opening
        if self.names and not named and not (going and p.id in self.gate.by):
            return False
        if named and going:
            self.gate.by.add(p.id)  # before anything is waited for: what p writes next is part of it too
        return True

    async def reach(self, p: Participant, named: bool) -> None:
        """The model is made to listen, for what ``p`` has written to be given to it. Raises if it could not be."""
        while self.gate.opening:  # somebody is just being given the model
            await asyncio.sleep(0.05)
        if self.names and not self.gate.open:
            if not named:
                raise RuntimeError("the exchange it was part of is over")
            self.gate.opening, self.gate.by = True, {p.id}
            await self.call(p)
            if not self.gate.open:
                raise RuntimeError("the model could not be made to listen")

    def touch(self) -> None:
        """Something is being said: the exchange goes on."""
        self.gate.touched = time.monotonic()

    def utterance_over(self) -> None:
        """The model takes an utterance to be over."""
        if self.gate.called is not None:
            print(f"  (the model took the utterance to be over {time.monotonic() - self.gate.called:.2f} s after its name was heard)", flush=True)
            self.gate.called = None

    async def switch(self, on: bool) -> None:
        """A meeting from here on (the model answers only when named), or a conversation with one person again."""
        if on == self.on or (on and not self.callable_by):
            if on and not self.callable_by:
                self.tell("The meeting mode cannot be turned on (the server has no name set for the voice to be called by)")
            # Nothing changes: the page that asked is told how it is, as are the others.
            await self.room.send_json({"type": "room.gate", "on": self.on})
            return
        self.shut()
        self.names[:] = self.callable_by if on else []
        self.room.gate = on
        await self.room.send_json({"type": "room.gate", "on": on})  # to everyone: one page's switch is the room's
        self.gate.open, self.gate.opening = not on, False
        for p in self.room.members:
            p.tape.clear()
        print(f"gate {'on: the model answers when named' if on else 'off: the model hears everything'}", flush=True)
        self.tell("Meeting mode on (the voice answers only when called by name)" if on else "Back to one to one (the voice answers everything said)")
        try:
            await self.sonic().renew()  # the instructions and the tools of a meeting are the model's from its beginning
        except Exception as error:  # noqa: BLE001
            print(f"  (no new stream for it: {error})", flush=True)

    async def step_back(self, content: object) -> dict | None:
        """The model takes the exchange to be over, or the words not to be for it: it hears no more until it is named again."""
        try:
            reason = json.loads(content if isinstance(content, str) and content else "{}").get("reason", "")
        except ValueError:
            reason = ""
        if self.busy():
            print(f"  (the model would step back, but an answer it asked for, or something typed, is still to be given: {reason})", flush=True)
        elif self.gate.open and not self.gate.answered:
            # Named, and it steps back without a word (going by how the talk before had ended): it is told to answer.
            print(f"  (the model would step back just after being named: told to answer instead: {reason})", flush=True)
            self.gate.answered = True
            return {"error": "Cannot step back: the name has just been called. Answer aloud to having been called."}
        elif self.gate.open and self.names:
            self.gate.open = False
            self.sonic().still()  # and whatever it says after all goes unsaid
            self.shut()
            print(f"gate closed by the model {self.since():.2f} s after the last words: {reason}", flush=True)
            self.tell(f"Nova Sonic stepped back (only listening again): {reason}")
        return None

    async def call(self, p: Participant, start: float | None = None, end: float = 0.0) -> None:
        """``p`` has named the model: it is given p's microphone from where that utterance began, and from then on.
        (Muted, it is not given. No ``start``: named in writing, and nothing said before is played to it.)"""
        seen = time.monotonic()
        if start is not None:
            self.gate.called = seen

        def before() -> None:
            if start is not None:
                self.log.close_open(of=p.id, at=start)  # the talk so far ends where this utterance begins
            self.log.close_open()

        def tape(after: float) -> list[tuple[float, bytes]]:
            return [] if start is None else [(at, frame) for at, frame in p.tape if at > after]

        def there() -> None:  # the one who called may have gone meanwhile, or the meeting ended
            if p not in self.room.members:
                raise RuntimeError(f"{p.name} has left")
            if not self.names:
                raise RuntimeError("the meeting mode is off")

        try:
            ready, told, opened, played = await self.sonic().address(p, before, tape, (start or 0.0) - 0.3, there)
            if not p.muted:  # (it may have been, meanwhile)
                self.give(p)
            self.gate.open, self.gate.touched, self.gate.answered = True, time.monotonic(), False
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
            self.gate.opening = False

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
            busy = self.busy() or self.sonic().hearing
            if self.gate.open and not busy and time.monotonic() - max(self.gate.touched, self.playback.until) > LINGER:
                self.gate.open = False
                self.shut()
                print("gate closed", flush=True)
                self.tell("The exchange is over: only listening again")
            elif not self.gate.open and not self.gate.opening and not busy:
                quiet = all(p.at() - p.ear["reach"] > 1.5 and not p.ear["partial"] for p in self.room.members if p.ears)
                if quiet:
                    try:
                        await self.sonic().spare()
                    except Exception as error:  # noqa: BLE001
                        print(f"  (no spare stream: {error})", flush=True)
                        await asyncio.sleep(5)
