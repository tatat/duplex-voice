"""The creature in the pages' frame. What it does is decided here, whichever model does the talking, and the pages
are told (Body): they draw it, and decide nothing.

What can be done to it, and to the place it is in, is the page's to say (pages.py: the definition beside the page).
From that come the tool the models are given, what the creature takes up by itself, and the words of the record.

What it does on its words is the fast model's to say: after each thing the voice says, Haiku reads the last few turns
and names something to do, or nothing (Director). The voice models are given no tool for it, so that their timing
stays their own (but for Nova Sonic, which has the tool too).

A call becomes one event, ``{"type": "character", <operation>: <its arguments>, ...}``, which is done (Body.move).
What is done is kept, in order, and is all that is kept of it: the pages are sent each operation with when it was
done, and work out what they draw from that; so is what the voice is told when it looks around.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import random
import time
from collections.abc import Callable

from anthropic.types import ToolParam

from . import llm, pages
from .pages import Definition

NAME = "do_action"


def description(whose: str = "assistant の") -> str:
    return f"{whose}体と、それがいる場所にできること。合うものだけ指定する。何もしないなら何も指定しない。"


def tool(definition: Definition) -> ToolParam:
    """The one tool by which any of the page's operations is done."""
    return {"name": NAME, "description": description(), "input_schema": definition.schema()}


# One by which Nova Sonic finds out how things are with its body, which moves by itself whoever else moves it:
# nothing can be written into its conversation without its answering aloud, but what a tool it called comes back
# with, it knows. What comes back is what has happened since it was last told, as it was written down, and how
# things are now (Talk.seen).
# The description says what it is asked in the words it is asked in (where it is, what it is doing): one that spoke
# of "how things are with the room" instead was called in one conversation of three. By the description alone it
# calls the tool when asked what it was doing before, and when asked what it is doing now it makes something up
# (which its body is then moved to match): its instructions say to look first (LOOKS). So told, it looks when asked
# what it is doing, was doing, or where it is, and not when asked something else.
LOOK = "look_around"
LOOKING = "自分の体がいまどこにいて、何をしているか、少し前から何が起きたかを確かめる。"
LOOKS = f"体は、話していないときも自分で動いている。いま何をしているか、さっきまで何をしていたかを聞かれたら、答える前に {LOOK} で確かめる。"


def body(definition: Definition) -> str:
    """For the voice models: that they have a body, and what it can do. They move it by saying so; nothing else is asked of them."""
    return f"\n- {definition.describe}体は言葉に合わせてひとりでに動くので、動き方は説明しない。"


def body_tool(definition: Definition) -> str:
    """The same, for a voice that moves itself as well (what it names is done as it says; Haiku adds what it left unnamed)."""
    return f"\n- {definition.describe}体は {NAME} で動かす。何かをしに行くと言うとき、気持ちがはっきり動いたときに、黙って呼ぶ。呼んでも話は止めない。動き方は説明しない。"


def event(definition: Definition, given: object) -> dict | None:
    """What is to be done (Body.move), from what the model asked for: only what the page has, and None for nothing at all."""
    ops = definition.given(given)
    return {"type": "character", **ops} if ops else None


_DIRECTOR = """あなたは、音声会話の相手（assistant）が体をどう動かすかを決める係です。assistant は小さな生きもので、話し相手（user）からはその姿と、それがいる場所が見えています。

assistant について:
{describe}

会話の最後のやりとりを読み、assistant の発言に合うものを do_action で指定してください。
{direct}
- 合うものがなければ、何も指定せずに呼ぶ。ふつうの受け答えには何も指定しない。迷ったら指定しない。"""
_DIRECT = "- 発言が、何かをする、どこかへ行く、何かを変えると言っているときだけ、それに当たるものを指定する。"


async def direct(turns: list[dict], definition: Definition) -> dict | None:
    """What the creature should do on what was said last, by the fast model; None for nothing."""
    # The last exchange only: what was said before it is over, and a model given it goes back to it (tea, once more).
    said = [t for t in turns if t.get("text", "").strip()]
    if said and said[-1]["role"] != "user":
        start = len(said) - 1
        while start > 0 and said[start - 1]["role"] != "user":
            start -= 1
        said = said[max(0, start - 1) :]
    lines = [f"{'user' if t['role'] == 'user' else 'assistant'}: {t['text'].strip()}" for t in said[-4:]]
    if not lines:
        return None
    response = await llm.client().messages.create(
        model=llm.FAST,
        max_tokens=1000,
        system=_DIRECTOR.format(describe=definition.describe, direct=definition.direct or _DIRECT),
        messages=[{"role": "user", "content": "会話:\n" + "\n".join(lines)}],
        tools=[tool(definition)],
        tool_choice={"type": "tool", "name": NAME},
        thinking={"type": "disabled"},
    )
    call = next((block for block in response.content if block.type == "tool_use"), None)
    return event(definition, call.input) if call else None


class Director:
    """Asks ``direct`` after each thing the voice says, one question at a time: what comes in meanwhile is asked next,
    the latest only. ``send(event)`` is given what it answers. ``await close()`` when the conversation is over: the question
    being asked is the conversation's, and is not left to go on after it. ``definition()``: the page's, as it is when
    a question is asked."""

    def __init__(self, send, definition: Callable[[], Definition]) -> None:
        self.send, self.definition, self.busy = send, definition, False
        self.next: tuple[list[dict], int] | None = None  # what was said meanwhile, to be looked at next
        self.of = 0  # which turn what is being sent was asked about, as whoever asked numbers them
        self.asking: asyncio.Task | None = None
        self.closed = False

    def said(self, turns: list[dict], of: int) -> None:
        if self.closed:
            return
        recent = [{"role": t["role"], "text": t.get("text", "")} for t in turns[-6:]]
        if self.busy:
            self.next = (recent, of)
            return
        self.busy = True
        self.asking = asyncio.ensure_future(self._run((recent, of)))

    async def close(self) -> None:
        """Nothing is asked, and nothing told, from here on."""
        self.closed, self.next = True, None
        if self.asking:
            self.asking.cancel()
            await asyncio.gather(self.asking, return_exceptions=True)

    async def _run(self, asked: tuple[list[dict], int] | None) -> None:
        try:
            while asked:
                recent, of = asked
                began, definition = time.monotonic(), self.definition()
                try:
                    moved = await direct(recent, definition)
                except Exception as error:  # noqa: BLE001 - the conversation goes on without it
                    print(f"  (the creature was not moved: {error})", flush=True)
                    moved = None
                if moved and self.definition() is not definition:
                    moved = None  # another page is shown meanwhile: what was asked for was the old one's to do
                if moved:
                    print(
                        f"  {time.monotonic() - began:5.2f} s  [move] {json.dumps({k: v for k, v in moved.items() if k != 'type'}, ensure_ascii=False)}",
                        flush=True,
                    )
                    try:
                        self.of = of
                        await self.send(moved)
                    except Exception as error:  # noqa: BLE001 - nor does what was said meanwhile wait behind it
                        print(f"  (the creature's move was not told: {error})", flush=True)
                asked, self.next = self.next, None
        finally:
            self.busy = False


QUIET = 15.0  # seconds of quiet after which what it does next is its own to choose again


# What happens to the creature, each with when. Nothing else is kept of it (Body), and these are kept with what is
# said, in the conversation's one history (transcript.py).
@dataclasses.dataclass(frozen=True)
class Did:
    """One of the page's operations is done (``op``, with ``args``). ``why``: how things were to begin with (begin);
    of its own accord (whim), for ``stay`` seconds; because the voice said so, or named it (said); or because the
    expert is asked something (asked)."""

    at: float
    op: str
    args: dict
    why: str
    stay: float = 0.0

    @property
    def own(self) -> bool:
        """Nobody asked for it: it is left for something else when its time is up."""
        return self.why in ("begin", "whim")


@dataclasses.dataclass(frozen=True)
class Heard:
    at: float


@dataclasses.dataclass(frozen=True)
class Said:
    """The voice speaks, for about ``seconds``."""

    at: float
    seconds: float


@dataclasses.dataclass(frozen=True)
class Asked:
    """The expert is being asked something (``on``), or no longer is."""

    at: float
    on: bool


@dataclasses.dataclass(frozen=True)
class Shown:
    """The page in the frame is ``page`` from here on: what was done before was another page's."""

    at: float
    page: pages.Page


Happened = Did | Heard | Said | Asked | Shown


class Body:
    """The creature as a conversation's pages see it (everyone in a room, the same): what is done to it and to its
    place, decided here and told to every page.

    All that is kept is what has happened, in order: which page is shown, the operations done and why, when it was
    spoken to and spoke, when the expert was asked. What it is doing, how long the talk has been quiet and what it should do next are all
    worked out from that, whenever they are asked. It is kept in ``history``, which is the conversation's where there
    is one: what is said is in it too, and is passed over here.

    What gives it something to do: its own life (``live``), which picks among what the page's definition lets it;
    a question with the expert; and what the voice's words or the voice itself ask for (``move``). They differ only
    in how long it is kept up: a whim for a while, the others until the talk has been quiet a while, after which
    either is left for a whim. Being spoken to and speaking do nothing to it.

    The pages are sent each operation as it is done, with when (seconds since the conversation began, which they
    are told the present of too), and a page that comes in is sent all of them (``state``): what is drawn is worked
    out from those by the page, the same on every one.
    """

    def __init__(
        self, send, history: list, note=None, page: pages.Page = pages.ROOM
    ) -> None:  # (the conversation's history: what is not the creature's is passed over)
        # ``note(line, why)``: what was done, in words, as it is (``why``: Did's).
        self.send, self.history, self.note = send, history, note or (lambda line, why: None)
        self.began = time.monotonic()
        self._begin(Shown(self.began, page))

    def _begin(self, shown: Shown) -> None:
        self.history.append(shown)
        begin = shown.page.definition.begin
        if begin:
            self.history.append(Did(shown.at, begin.op, begin.args, "begin", begin.stay[0]))

    # ---- what the history says

    def _shown(self) -> int:
        """Where in the history the page there is now was shown."""
        return next(at for at in range(len(self.history) - 1, -1, -1) if isinstance(self.history[at], Shown))

    @property
    def page(self) -> pages.Page:
        return self.history[self._shown()].page

    @property
    def definition(self) -> Definition:
        return self.page.definition

    def done(self) -> list[Did]:
        """All that was done in the page there is now."""
        return [event for event in self.history[self._shown() :] if isinstance(event, Did)]

    def last(self) -> Did | None:
        """What it took up last: the last operation done that the record tells of."""
        return next((did for did in reversed(self.done()) if self.definition.ops[did.op].told), None)

    def timed(self) -> Did | None:
        """What its next whim waits for: what it took up last, or what it last did by itself, whether or not the
        record tells of that."""
        return next((did for did in reversed(self.done()) if self.definition.ops[did.op].told or did.own), None)

    @property
    def thinking(self) -> bool:
        return next((event.on for event in reversed(self.history) if isinstance(event, Asked)), False)

    def talked(self) -> float:
        """When the talk last was: the last word heard, the end of the voice's own words, what was done on its
        account. (Nothing yet: when the conversation began.)"""
        last, until = self.began, 0.0
        for event in self.history:
            if isinstance(event, Said):
                until = max(until, event.at) + event.seconds
            if isinstance(event, (Heard, Said, Asked)) or (isinstance(event, Did) and not event.own):
                last = event.at
        return max(last, until)

    def event(self, happened: Did | Asked) -> dict:
        """As a page is sent it."""
        at = round(happened.at - self.began, 3)
        if isinstance(happened, Asked):
            return {"at": at, "kind": "app", "name": "asking", "on": happened.on}
        return {"at": at, "kind": "op", "name": happened.op, "args": happened.args, "why": happened.why}

    def _sent(self, message: dict) -> dict:
        return {**message, "now": round(time.monotonic() - self.began, 3)}

    def state(self) -> dict:
        """The page there is, and all that has happened in it: what a page coming in is sent."""
        shown = self._shown()
        events = [self.event(event) for event in self.history[shown:] if isinstance(event, Asked | Did)]
        asking = next((event.on for event in reversed(self.history[:shown]) if isinstance(event, Asked)), False)
        if asking:  # the expert was being asked as the page was shown (by the expert, as likely as not)
            events.insert(0, self.event(Asked(self.history[shown].at, True)))
        return self._sent({"type": "stage.events", "page": {"url": self.page.url, "name": self.definition.name}, "events": events})

    def now(self) -> str:
        """How things are, in words: the last of each operation the record tells of."""
        latest: dict[str, Did] = {}
        for did in self.done():
            if self.definition.ops[did.op].told:
                latest.pop(did.op, None)
                latest[did.op] = did  # (in the order they were last done)
        return "; ".join(self.definition.ops[did.op].line(did.args) for did in latest.values()) or "nothing has been done yet"

    def told(self, did: Did, definition: Definition | None = None) -> str:
        """What was done, in words (``definition``: the page's it was done in, where that is not the one there is)."""
        line = (definition or self.definition).ops[did.op].line(did.args)
        if did.why == "begin":
            return f"to begin with, {line}"
        return f"{line}{', of its own accord' if did.why == 'whim' else ', while the expert is asked' if did.why == 'asked' else ''}"

    def taken(self) -> list[tuple[Did | Shown, str]]:
        """All that the record tells of, each with what that was in words: what was done, in whichever page, and
        each page shown after the first."""
        told: list[tuple[Did | Shown, str]] = []
        definition: Definition | None = None
        for event in self.history:
            if isinstance(event, Shown):
                if definition:
                    told.append((event, f"the page the user sees was changed: the creature and its place are now {event.page.definition.name}"))
                definition = event.page.definition
            elif isinstance(event, Did) and definition and definition.ops[event.op].told:
                told.append((event, self.told(event, definition)))
        return told

    # ---- what happens

    async def show(self, page: pages.Page) -> None:
        """Another page is shown from here on, on every page: things are as it has them to begin with, and what it
        has for a question with the expert is done, where one is being asked."""
        asking = self.thinking
        self._begin(Shown(time.monotonic(), page))
        await self.send(self.state())
        if asking and self.definition.asking:
            await self._did(self.definition.asking.op, self.definition.asking.args, "asked")

    async def _did(self, op: str, args: dict, why: str, stay: float = 0.0) -> None:
        did = Did(time.monotonic(), op, args, why, stay)
        self.history.append(did)
        if self.definition.ops[op].told:
            self.note(self.told(did), why)
        await self.send(self._sent({"type": "stage.event", "event": self.event(did)}))

    async def live(self) -> None:
        """Its own life, while the conversation lasts, talk or no talk: one of the things the page lets it do while
        nothing goes on, a while, and another. What it took up on the talk's account it stays at until the talk has
        been quiet a while."""
        while True:
            await asyncio.sleep(0.5)
            now, last = time.monotonic(), self.timed()
            if last is None:
                due = now - self.history[self._shown()].at > 2
            elif last.own:
                due = now >= last.at + last.stay
            else:
                due = not self.thinking and now - self.talked() > QUIET
            # (Not what was done last, of the same operation, where the record tells of it: that is how things are.)
            latest = {did.op: did.args for did in self.done() if self.definition.ops[did.op].told}
            among = [idle for idle in self.definition.idle if latest.get(idle.op) != idle.args]
            if not due or not among:
                continue
            idle = random.choice(among)
            await self._did(idle.op, idle.args, "whim", idle.stay[0] + random.random() * (idle.stay[1] - idle.stay[0]))

    def heard(self) -> None:
        """A person speaks. It goes on with what it is doing: it talks from wherever it is, whatever it is at."""
        self.history.append(Heard(time.monotonic()))

    def said(self, text: str) -> None:
        """The voice speaks, for about as long as the words take. That changes nothing either."""
        self.history.append(Said(time.monotonic(), len(text) * 0.13))

    async def asking(self, on: bool) -> None:
        """A question is with the expert: the pages are told, and what the page's definition has for it is done,
        until something else is asked of it or the talk has been quiet a while (live)."""
        if on == self.thinking:
            return
        asked = Asked(time.monotonic(), on)
        self.history.append(asked)
        await self.send(self._sent({"type": "stage.event", "event": self.event(asked)}))
        if on and self.definition.asking:
            await self._did(self.definition.asking.op, self.definition.asking.args, "asked")

    async def move(self, event: dict) -> None:
        """What the voice's words, or the voice itself, ask for (``event``: operations, each with its arguments).
        The same whichever asked: either way it is what the voice meant to do. What it is at already on the talk's
        account is nothing new; what it was at as a whim is, from now on, what it said it would do, and it stays at
        it as long."""
        for op, args in event.items():
            known = self.definition.ops.get(op)
            if not known or not known.fits(args):
                continue
            last = next((did for did in reversed(self.done()) if did.op == op), None)
            if known.told and last and last.args == args and not last.own:
                continue
            await self._did(op, args, "said")
