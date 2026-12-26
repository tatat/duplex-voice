"""The voice on its way to the pages: what they were given, what they have played of it, and what is dropped when it is cut in on."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass

from ..nova import speech
from ..stretch import Stretch
from .rooms import Room

FRAME = 24000  # bytes of the voice in one message to the page: half a second
OUTSTANDING = 100  # units of the voice, and things said, kept waiting for a page to report having played them


@dataclass
class Unit:
    """A piece of the voice that the pages say they began to play, and have played."""

    key: object  # what whoever gave it calls it
    started: bool = False
    over: bool = False


@dataclass
class Line:
    """Words about to be said, and the unit that carries them."""

    turn: dict  # of the transcript
    text: str
    unit: object


class Playback:
    """The voice of a room's conversation, as its pages play it.

    It comes in units: whoever gives it may name the unit each piece belongs to (any value of its own). Each unit is
    given a number here, the pages are sent a mark where it begins and where it ends, and they report when they begin
    to play it and when they have played all of it (``play``, ``played``).
    """

    def __init__(
        self,
        room: Room,
        played: Callable[[object, bool], None],
        since: Callable[[], float],
        tts,
        speaker: int,
        speed: float | None,
    ) -> None:
        """``played``: told when a unit begins to be played, and (true) when the pages are done with it. ``since``:
        seconds since the last words heard, for the log. ``tts``, ``speaker``: another voice, that reads what the model
        writes (``read``; None: the model's own is played). ``speed``: how much faster than it comes the model's own voice is played."""
        self.room, self.report, self.since, self.tts, self.speaker = room, played, since, tts, speaker
        self.faster = Stretch(speed) if speed and speed > 1.01 else None
        self.until = 0.0  # when the pages will have played what they were given, as far as can be told from here
        self.cut = 0  # how many times the voice has been cut in on: what was begun before the last is dropped
        self.queue: asyncio.Queue[tuple[int, str, object]] = asyncio.Queue()  # to be read out by the other voice: (cut, text, unit)
        self.turn = asyncio.Lock()  # to give the pages a piece
        self.unit: object = None  # the one being given now
        self.unit_ids = self.said_ids = 0
        self.wired: dict[object, int] = {}  # a unit -> the number the pages know it by
        self.units: dict[int, Unit] = {}  # until it has been played
        self.lines: list[Line] = []  # what was about to be said, until it has been heard
        self.acked = False  # a page has said what it plays

    @property
    def sounding(self) -> bool:
        """The pages are playing the voice now, or are about to."""
        return time.monotonic() < self.until

    def going(self, margin: float = 0.0) -> bool:
        """The voice is being played, is still to be read out, or was played until ``margin`` seconds ago."""
        return not self.queue.empty() or time.monotonic() < self.until + margin

    def expect(self, turn: dict, text: str, unit: object = None) -> object:
        """``text``, written at the end of ``turn``, is about to be said: its voice is on the way. Returns the unit
        that carries it: ``unit``, or, where the other voice is to read it, one of its own."""
        if self.tts and unit is None:
            self.said_ids += 1
            unit = ("read", self.said_ids)
        if unit is not None:
            self.lines.append(Line(turn, text, unit))
            del self.lines[:-OUTSTANDING]
        self.until = max(self.until, time.monotonic() + 1.5)  # not a quiet moment
        return unit

    def read_out(self, text: str, unit: object, cut: int) -> None:
        """The other voice is to read ``text``, unless the voice was cut in on since it was at ``cut``."""
        if cut == self.cut:
            self.queue.put_nowait((cut, text, unit))

    async def voice(self, pcm: bytes, unit: object = None) -> None:
        """A piece of the model's own voice."""
        if self.faster:
            pcm = self.faster.feed(pcm)
        if pcm:
            await self.play(pcm, unit)

    async def voice_over(self, unit: object = None) -> None:
        """The last of something the model said: what is left of a voice that is being shortened."""
        rest = self.faster.flush() if self.faster else b""
        if rest:
            await self.play(rest, unit)
        if unit is not None:
            await self.unit_over(unit)

    async def play(self, pcm: bytes, unit: object = None) -> None:
        """The voice, to every page. ``unit``: what it is a piece of."""
        cut = self.cut
        async with self.turn:  # one piece at a time: the mark before it is its own, whatever else is played beside it
            if cut == self.cut:  # (not cut in on while it waited its turn)
                await self._play(pcm, unit, cut)

    async def _play(self, pcm: bytes, unit: object, cut: int) -> None:
        if unit != self.unit:
            self.unit = unit
            if unit is not None and unit not in self.wired:
                self.unit_ids += 1
                self.wired[unit] = self.unit_ids
                self.units[self.unit_ids] = Unit(unit)
                for old in list(self.units)[:-OUTSTANDING]:  # never said to have been played: not waited for for ever
                    gone = self.units.pop(old)
                    self.wired.pop(gone.key, None)
                    if not gone.over:
                        self.report(gone.key, True)
            await self.room.send_json({"type": "voice.unit", "id": self.wired.get(unit, 0)})  # 0: of no unit
        self.until = max(time.monotonic() + 0.25, self.until) + len(pcm) / 48000
        for at in range(0, len(pcm), FRAME):  # a sentence in one frame is more than some carriers pass
            if cut != self.cut:
                return  # cut in on between two frames: the pages have dropped what they had, and get no more of it
            await self.room.send_bytes(pcm[at : at + FRAME])
            await asyncio.sleep(0)  # the pages' writers, and whoever cuts in, between two frames

    async def unit_over(self, unit: object) -> None:
        """All of ``unit`` has been given to the pages."""
        if unit in self.wired:
            await self.room.send_json({"type": "voice.unit", "id": self.wired[unit], "end": True})
        if unit == self.unit:
            self.unit = None

    def played(self, event: dict) -> None:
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
            self.lines = [line for line in self.lines if self.wired.get(line.unit, number) >= number]
        if event.get("done") is not True:
            if unit.started:
                return
            unit.started = True
            self.report(unit.key, False)
            if not unit.over:
                return  # (else: a page had dropped it, and another plays it after all. Nothing more is waited for.)
        elif not unit.over:
            unit.over = True
            self.report(unit.key, True)
        if not unit.started:
            return  # dropped unplayed by that page: another may still say it began it
        del self.units[number]
        self.wired.pop(unit.key, None)
        self.lines = [line for line in self.lines if line.unit != unit.key]  # heard: no cut takes it back
        if not self.units and not self.lines and self.queue.empty():  # nothing more is on its way: not a guess any more
            self.until = min(self.until, time.monotonic())

    def _unsaid(self) -> None:
        """What was about to be said and no page began to play is taken out of the record.

        Only where the pages say what they play (a script standing in for a page may not; see ``played``), and only
        words whose voice is known (``expect``'s ``unit``)."""
        started = {unit.key for unit in self.units.values() if unit.started}
        for line in reversed(self.lines if self.acked else []):  # (those played to the end are no longer among them)
            if line.unit not in started and line.turn["text"].endswith(line.text):
                line.turn["text"] = line.turn["text"][: -len(line.text)]
                print(f"  (not heard, having been cut in on: taken out of the record: {line.text.strip()})", flush=True)
        self.lines = []
        self.units, self.wired, self.unit = {}, {}, None

    async def hush(self) -> None:
        """Someone has cut in: what is waiting to be played, or to be read out, is dropped, on every page."""
        self._unsaid()
        self.until, self.cut = 0.0, self.cut + 1
        while not self.queue.empty():
            self.queue.get_nowait()
        if self.faster:
            self.faster.reset()
        await self.room.send_json({"type": "clear"})

    async def read(self) -> None:
        """The other voice reads what the model writes, a phrase or two at a time so that it starts soon."""
        while True:
            cut, text, unit = await self.queue.get()
            for piece in speech.pieces(text):
                if cut != self.cut:
                    break
                began = False
                try:
                    # As the engine makes it, where it can: the beginning is heard while the rest is still being made.
                    async for samples in self.tts.stream(piece, self.speaker):
                        if cut != self.cut:
                            break
                        if not began:
                            began = True
                            print(f"  {self.since():5.2f} s  [voicevox] {piece}", flush=True)
                        await self.play(speech.pcm16(samples), unit)
                except Exception as error:  # noqa: BLE001
                    print(f"  (not read{' to the end' if began else ''}: {piece}: {error})", flush=True)
                    continue
                if cut != self.cut:
                    break
            else:
                await self.unit_over(unit)
