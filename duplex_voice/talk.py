"""What a conversation is, whoever does the talking: all that happens in it, in order (``history``: what is said,
Transcript's turns, and between them what happens to the creature in the pages' room, character.py), what is kept
of it in fewer words (Memory), and the expert behind the voice.

Whatever talks (Nova Sonic, GPT-Live, the fast model with ears and a mouth of its own) tells this what goes on,
as a speech model would put it: someone was heard (``heard``), something is about to be said (``saying``), a tool was
called (``used``), the expert is being asked (``asking``, ``think``). What follows from it is done here, once: the
creature is moved, on the voice's words (Haiku: Director) or by the voice's own tool; the voice is told what has happened to it when it looks
around (``seen``); and the transcript anyone is shown (``script``) is read from the one history, with what the
creature took up where it did.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from typing import ClassVar

from . import character, expert, files, pages, transcript, voice, writer
from .memory import Memory
from .transcript import Speaker, Transcript

TOLD = 1000  # characters of what the expert wrote in the chat that a reader of the transcript is told


@dataclasses.dataclass(frozen=True)
class Wrote:
    """The expert wrote something in the chat (Markdown), beside what the voice says: kept in the history where it was."""

    at: float
    text: str
    breaks: ClassVar[bool] = True  # what the voice says after it is another turn (Transcript.note)

    def told(self) -> str:
        """As a reader of the transcript is told of it."""
        cut = self.text if len(self.text) <= TOLD else f"{self.text[:TOLD]}…"
        return f"the expert wrote in the chat (shown to the user, not spoken):\n{cut}"


class Talk:
    """One conversation's: the transcript, the notes, the creature, and what is asked of the expert.

    ``send`` tells the pages where the creature is. ``digest`` (over, keep): with more turns than ``over`` not yet in
    the notes, all but the last ``keep`` are put there (None: no notes are kept). ``since`` says how long after the
    last words heard a line of the log is printed. ``store``: where the files attached to the conversation are kept,
    as ``room``'s (None: none can be attached). ``sandbox``: where the expert runs scripts (None: it runs none).
    ``shelf``: where the conversation's pages are kept, as ``room``'s: the one it begins with, and what is written from it.
    """

    def __init__(
        self,
        send: Callable[[dict], Awaitable[None]],
        shelf: pages.Shelf | pages.S3Shelf,
        *,
        digest: tuple[int, int] | None = None,
        clock: Callable[[str], float] | None = None,
        turns: list[dict] | None = None,
        many: Callable[[], bool] | None = None,
        tell: Callable[..., None] | None = None,
        since: Callable[[], str] | None = None,
        store: files.Store | None = None,
        room: str = "",
        sandbox: object = None,
    ) -> None:
        self.send = send
        self.many = many or (lambda: False)
        self.since = since or (lambda: " " * 7)
        # All that happens, in order: what is said (the log's turns) and what happens to the creature (the body's).
        # ... what the expert writes in the chat (Wrote) and the files attached (files.Attached).
        self.history: list[character.Happened | Wrote | files.Attached | dict] = []
        self.files = files.Files(store, room, self.attached) if store else None
        self.sandbox = sandbox
        # The page written for this conversation, and whoever writes it (asked by the voice or the expert: used, expert.py).
        self.draft = shelf.draft(room)
        self.say = tell or (lambda *said, **how: None)  # what is going on behind the voice, for the pages to show
        self.writer = writer.Writer(self, lambda text: self.say(text, "page"), self.written)
        self.reshaped: Callable[[], object] = lambda: None  # for whoever has the voice told what its body now is
        self.reported: Callable[[str], object] = lambda text: None  # and what whoever wrote the page says of it
        self.log = Transcript(clock or (lambda who: 0.0), self.history, turns)
        self.memory = Memory(self.log, self.script, tell or (lambda *said, **how: None), *digest) if digest else None
        # Where the creature is, the same on every page. What is shown is the shelf's from the first: the page last
        # shown in this conversation, or the app's own, copied there. (Read and written here, where the conversation
        # is made: a bucket is asked a few times, once for each conversation.)
        self.body = character.Body(send, self.history, self.happened, page=self.draft.opening())
        self.noticed: Callable[[str], object] = lambda line: None
        self.director = character.Director(self.directed, lambda: self.body.definition)
        self.turn = 0  # the last turn of a user's that the voice itself heard (other ears may hear more)
        # the one of those in which the voice last did, through its tool, each of the page's operations
        self.named: dict[str, int] = {}
        self.told = 0.0  # when the voice was last told what had happened to the creature (seen)
        self.waiting = 0  # the questions the expert is being asked
        self.life: asyncio.Future | None = None

    @property
    def turns(self) -> list[dict]:
        return self.log.turns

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
        await self.director.close()
        await self.writer.close()
        if self.files:
            await self.files.close()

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

    def typed(self, text: str, who: Speaker) -> dict:
        """What ``who`` wrote to the voice: a turn like one heard, but for its words, which are as they were written."""
        turn = self.log.typed(text, who)
        if self.memory:
            self.memory.grown()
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
        self.director.said(self.turns, self.turn)

    def events(self) -> dict[int | None, list[str]]:
        """What the creature took up once each turn had begun and before the next did, and what was written in the
        chat and attached to it meanwhile, in words, by the turn (its id()); and, by None, what there was of these
        before anything was said."""
        words = {id(did): line for did, line in self.body.taken()}
        words |= {id(entry): entry.told() for entry in self.history if isinstance(entry, Wrote | files.Attached)}
        between = {turn: [words[id(entry)] for entry in entries if id(entry) in words] for turn, entries in self.log.between().items()}
        return {turn: lines for turn, lines in between.items() if lines}

    def script(self, partials: dict[str, tuple[float, str]] | None = None) -> list[dict]:
        """The transcript as anyone asked about the conversation is shown it, a line to a turn: what was said and,
        under it, what the creature took up before the next thing was (under the first, what it took up before
        anything was). ``partials``: what the other ears have heard so far of words not yet final
        (Transcript.with_partials)."""
        many, events, turns = self.many(), self.events(), self.turns
        shown = self.log.with_partials(partials) if partials else turns
        rows: list[dict] = []
        for turn, as_heard in zip(turns, shown, strict=True):
            before = [f"event (before this): {event}" for event in ([] if rows else events.get(None, []))]
            after = [f"event: {event}" for event in events.get(id(turn), [])]
            rows.append({"role": turn["role"], "text": "\n".join([transcript.spoken(as_heard, many), *before, *after])})
        return rows

    # ---- the chat

    async def wrote(self, text: str) -> None:
        """The expert writes in the chat: kept where it was written, and shown on every page."""
        self.history.append(Wrote(time.monotonic(), text))
        await self.send({"type": "chat.note", "text": text})

    async def attached(self, file: files.Attached) -> None:
        """A file has come into the conversation (Files): kept where it came, and shown on every page."""
        assert self.files
        self.history.append(file)
        await self.send({"type": "attachment", "file": self.files.shown(file)})

    def shown(self, since: dict | None = None) -> list[dict]:
        """The conversation as a page coming in is shown it, in order, from the turn ``since`` (None: from the
        beginning): the turns that say something (``{"role", "text", ...}``), what was written in the chat
        (``{"note"}``) and the files attached (``{"file"}``)."""
        begun = since is None
        rows: list[dict] = []
        for entry in self.history:
            begun = begun or entry is since
            if not begun:
                continue
            if isinstance(entry, dict):
                if entry["text"].strip():
                    rows.append(entry)
            elif isinstance(entry, Wrote):
                rows.append({"note": entry.text})
            elif isinstance(entry, files.Attached) and self.files:
                rows.append({"file": self.files.shown(entry)})
        return rows

    # ---- the creature

    async def show(self, page: pages.Page) -> None:
        """Another page is shown in the frame from here on: another creature, which can do other things."""
        print(f"  {self.since()}  [page] {page.definition.name} ({page.url})", flush=True)
        await self.body.show(page)
        self.named = {}
        self.reshaped()

    async def written(self, text: str) -> None:
        """Whoever writes the page has done a piece of work, and says what (Writer's ``done``): for the voice to know."""
        self.say(f"The page's writer: {text}", "page", done=True)
        self.reported(text)

    def happened(self, line: str, why: str) -> None:
        """The creature has taken something up (Body's ``note``). What it took up by itself is for whoever would have
        the voice notice it (``noticed``)."""
        if why == "whim":
            self.noticed(line)

    def seen(self, told: bool = True) -> dict:
        """What a tool's result tells the voice of its body and the room: what has happened since it was last told,
        and how things are now. ``told`` false: not told yet (whoever asks says so once it is: ``self.told``)."""
        now = time.monotonic()

        def ago(at: float) -> str:
            seconds = int(now - at)
            return f"{seconds // 60} min ago" if seconds >= 60 else f"{max(seconds, 1)} s ago"

        lines = [f"{ago(did.at)}: {line}" for did, line in self.body.taken() if did.at > self.told]
        if told:
            self.told = now
        return {"situation": "\n".join([*lines, f"latest: {self.body.now()}"])}

    def renewed(self, at: float) -> None:
        """The voice is another from here on (a new stream), which was told the conversation as it was at ``at``, and
        with it what the creature had taken up till then: when it looks, it is told what has happened since."""
        self.told = at

    async def moved(self, event: dict) -> None:
        """The creature is to move, by the voice's words or by the voice itself."""
        print(f"  {self.since()}  [moved] {json.dumps({k: v for k, v in event.items() if k != 'type'}, ensure_ascii=False)}", flush=True)
        await self.body.move(event)

    async def directed(self, event: dict) -> None:
        """What Haiku would have the creature do on the voice's words: but for what the voice has named itself,
        in the turn those words were said in or since (Haiku's answer may come a turn late)."""
        of = self.director.of
        for key, named in self.named.items():
            if key in event and named >= of:
                print(f"  (the voice has named its own: not {key} {event[key]})", flush=True)
                event = {k: v for k, v in event.items() if k != key}
        if len(event) < 2:  # nothing but its type
            return
        await self.moved(event)

    async def used(self, name: str | None, content: object) -> dict | None:
        """A tool of the creature's, called by the voice: done at once, and what the voice is told of it (what has
        happened to its body since it was last told, and how things are now), so that it need not wait to go on.
        None: not one of the creature's."""
        if name == character.NAME:
            event = character.event(self.body.definition, content)
            if event:
                for key in event:
                    if key != "type":
                        self.named[key] = self.turn  # of this, in this turn, Haiku has no say (directed)
                await self.moved(event)
            else:
                print(f"  (do_action with nothing to do: {content})", flush=True)
            return self.seen()
        if name == voice.ASK_BUILDER:
            try:
                given = json.loads(content) if isinstance(content, str) else content
            except ValueError:
                given = None
            return {"result": self.writer.ask(given.get("request") if isinstance(given, dict) else None)}
        if name == character.LOOK:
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
        return expert.think(self.script() if turns is None else turns, question, tell=tell, talk=self)
