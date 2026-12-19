"""What a conversation is, whoever does the talking: what has been said (Transcript), what is kept of it in fewer
words (Memory), the creature in the pages' room and what happens to it (character.py), and the expert behind the voice.

Whatever talks (Nova Sonic, GPT-Live, the fast model with ears and a mouth of its own) tells this what goes on,
as a speech model would put it: someone was heard (``heard``), something is about to be said (``saying``), a tool was
called (``used``), the expert is being asked (``asking``, ``think``). What follows from it is done here, once: the
creature is moved, on the voice's words (Haiku: Director) or by the voice's own tool; what happens to it is written
down, for the voice to be told when it looks around (``seen``) and kept with what was said; and the transcript
anyone is shown (``script``) is this one.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable

from . import character, expert, transcript
from .memory import Memory
from .transcript import Speaker, Transcript

# What has happened to the creature, as the voice is told it: so many lines at most, none older than so many seconds.
JOURNAL = 8
FRESH = 180.0


class Talk:
    """One conversation's: the transcript, the notes, the creature, and what is asked of the expert.

    ``send`` tells the pages where the creature is. ``haiku``: the fast model reads what is said for something the
    creature should go and do. ``digest`` (over, keep): with more turns than ``over`` not yet in the notes, all but the
    last ``keep`` are put there (None: no notes are kept). ``since`` says how long after the last words heard a line
    of the log is printed.
    """

    def __init__(
        self,
        send: Callable[[dict], Awaitable[None]],
        *,
        haiku: bool = True,
        digest: tuple[int, int] | None = None,
        clock: Callable[[str], float] | None = None,
        turns: list[dict] | None = None,
        many: Callable[[], bool] | None = None,
        tell: Callable[..., None] | None = None,
        since: Callable[[], str] | None = None,
    ) -> None:
        self.many = many or (lambda: False)
        self.since = since or (lambda: " " * 7)
        self.log = Transcript(clock or (lambda who: 0.0), turns)
        self.turns = self.log.turns
        self.memory = Memory(self.log, self.many, tell or (lambda *said, **how: None), *digest) if digest else None
        # Where the creature is, the same on every page; and what has happened to it lately (seen).
        self.body = character.Body(send, self.happened)
        self.journal: deque[tuple[float, str]] = deque(maxlen=JOURNAL)
        self.noticed: Callable[[str], object] = lambda line: None
        self.director = character.Director(self.directed) if haiku else None
        self.turn = 0  # the last turn of a user's that the voice itself heard (other ears may hear more)
        # the one of those in which the voice last named, through its tool, something for the creature to do; a face for it
        self.named: dict[str, int | None] = {"do": None, "expression": None}
        self.told = 0.0  # when the voice was last told what had happened to the creature (seen)
        self.waiting = 0  # the questions the expert is being asked
        self.life: asyncio.Future | None = None

    async def start(self) -> None:
        """The creature's own life begins: it goes on while it talks."""
        self.life = asyncio.ensure_future(self.body.live())

    async def close(self) -> None:
        """Nothing is done for the conversation any more: the creature is still, and nobody is asked on its account."""
        working = [task for task in [self.life, *(self.memory.pending() if self.memory else [])] if task]
        self.life = None
        for task in working:
            task.cancel()
        await asyncio.gather(*working, return_exceptions=True)
        if self.director:
            await self.director.close()

    # ---- what is said

    def note(self, role: str, text: str, who: Speaker | None = None) -> dict:
        """A turn of the transcript, begun or gone on with."""
        turn, begun = self.log.note(role, text, who)
        if begun and self.memory:
            self.memory.grown()
        return turn

    def heard(self, text: str, who: Speaker | None = None) -> dict:
        """What the voice heard said to it (``who``: by whom, where there are several)."""
        turn = self.note("user", text, who)
        self.turn = turn["id"]
        self.body.heard()
        return turn

    def saying(self, text: str, end: str = "", aside: bool = False) -> dict:
        """What the voice is about to say: kept (with ``end`` after it), read for something to go and do, and said.
        ``aside``: a word about what its body has just taken up by itself, which is not read for anything to do."""
        turn = self.note("assistant", text + end)
        if not aside:
            self.direct()
        self.body.said(text)
        return turn

    def direct(self) -> None:
        """Haiku reads what has just been said for something the creature should go and do."""
        if self.director:
            self.director.said(self.turns, self.turn)

    def script(self, turns: list[dict] | None = None) -> list[dict]:
        """The transcript as anyone asked about the conversation is shown it: with what happened in the room."""
        many = self.many()
        return [{"role": turn["role"], "text": transcript.told(turn, many)} for turn in (self.turns if turns is None else turns)]

    # ---- the creature

    def happened(self, line: str, kept: bool, whim: bool = False) -> None:
        """Something has happened to the creature (Body's ``note``): for the voice when it looks around, and, what it
        did on the conversation's account, kept with what was said. What it took up by itself (``whim``) is for
        whoever would have the voice notice it (``noticed``)."""
        self.journal.append((time.monotonic(), line))
        if kept:
            self.log.happened(line)
        if whim:
            self.noticed(line)

    def seen(self) -> dict:
        """What a tool's result tells the voice of its body and the room: what has happened since it was last told,
        as it was written down, and how things are now."""
        now = time.monotonic()

        def ago(at: float) -> str:
            seconds = int(now - at)
            return f"{seconds // 60} min ago" if seconds >= 60 else f"{max(seconds, 1)} s ago"

        lines = [f"{ago(at)}: {line}" for at, line in self.journal if at > max(self.told, now - FRESH)]
        self.told = now
        return {"situation": "\n".join([*lines, f"now: {self.body.now()}"])}

    def renewed(self) -> None:
        """The voice is another from here on (a new stream), which knows what was said and what was done on the
        conversation's account, and of the rest nothing: it is told the last of it over again when it looks."""
        self.told = 0.0

    async def moved(self, event: dict) -> None:
        """The creature is to move, by the voice's words or by the voice itself."""
        print(f"  {self.since()}  [moved] {json.dumps({k: v for k, v in event.items() if k != 'type'}, ensure_ascii=False)}", flush=True)
        await self.body.move(event)

    async def directed(self, event: dict) -> None:
        """What Haiku would have the creature do on the voice's words: but for what the voice has named itself,
        something to do or a face, in the turn those words were said in or since (Haiku's answer may come a turn late)."""
        of = self.director.of if self.director else None
        for key, named in self.named.items():
            if key in event and named is not None and of is not None and named >= of:
                print(f"  (the voice has named its own: not {key} {event[key]})", flush=True)
                event = {k: v for k, v in event.items() if k != key}
        if len(event) < 2:  # nothing but its type
            return
        await self.moved(event)

    async def used(self, name: str | None, content: object) -> dict | None:
        """A tool of the creature's, called by the voice: done at once, and what the voice is told of it (with what
        else has happened to its body), so that it need not wait to go on. None: not one of the creature's."""
        if name == character.NAME:
            event = character.event(content)
            if event:
                for key in self.named:
                    if key in event:
                        self.named[key] = self.turn  # of this, in this turn, Haiku has no say (directed)
                await self.moved(event)
            else:
                print(f"  (do_action with nothing to do: {content})", flush=True)
            return self.seen()
        if name == character.LOOK:
            # How things are with its body, which Haiku and its own life move too: as words it then knows.
            found = self.seen()
            print("  [look_around] " + found["situation"].replace("\n", " / "), flush=True)
            return found
        return None

    # ---- the expert

    @contextlib.asynccontextmanager
    async def asking(self) -> AsyncIterator[None]:
        """While the expert is being asked something: the creature is at its desk until nothing is asked any more."""
        self.waiting += 1
        try:
            await self.body.asking(True)  # given up while the pages are being told, it is no longer asked all the same
            yield
        finally:
            self.waiting -= 1
            if not self.waiting:
                await self.body.asking(False)

    def think(self, question: str = "", tell: Callable[[str], None] | None = None, turns: list[dict] | None = None) -> AsyncGenerator[str]:
        """The expert's answer, a part at a time, from the transcript (``turns``: as someone else has put it together)."""
        return expert.think(self.script() if turns is None else turns, question, tell=tell)
