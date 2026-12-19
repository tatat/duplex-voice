"""The creature in the page's room. Where it is and what it does is decided here, whichever model does the talking,
and the pages are told (Body): they draw it, and decide nothing.

What it goes and does on its words is the fast model's to say: after each thing the voice says, Haiku reads the last
few turns and names something to do, and a face, or nothing (Director). The voice models are given no
tool for it, so that their timing stays their own (but for Nova Sonic, which has the tool too: OWN).

The places, what can be done at each, and the faces are the page's own (room.json, which the page is built with), read
here so that the tool offers exactly what the page can draw. A call becomes one event, ``{"type": "character", ...}``,
which moves the body (Body.move). What happens to the body is kept, in order, and is all that is kept of it: where it
is and what it does are worked out from that, and so is what the voice is told when it looks around.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import random
import time
from pathlib import Path

from anthropic.types import ToolParam

from . import llm

PLAN = json.loads((Path(__file__).parent / "room.json").read_text())
PLACES: dict = PLAN["places"]
EXPRESSIONS: dict = PLAN["expressions"]
# Everything it can do, and where: each thing is done at one place, so that naming it says where to go as well.
WHERE: dict[str, str] = {act: key for key, place in PLACES.items() for act in place["acts"]}
assert len(WHERE) == sum(len(place["acts"]) for place in PLACES.values()), "an act at two places"
ACTS = sorted(WHERE)

NAME = "do_action"


def _doable() -> str:
    return "\n".join(f"{act}: {label}（{place['name']}）" for place in PLACES.values() for act, label in place["acts"].items())


def _description(whose: str) -> str:
    return (
        f"部屋の中にいる{whose}体で何かをする。すること、表情を、合うものだけ指定する。何もしないなら何も指定しない。"
        "することを指定すると、体はそれをする場所へ行く。\nすること:\n"
        + _doable()
        + "\n表情: "
        + "、".join(f"{key}（{label}）" for key, label in EXPRESSIONS.items())
    )


DESCRIPTION = _description("assistant の")
SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "do": {"type": "string", "enum": ACTS, "description": "すること。続けているあいだ、その場所にいる"},
        "expression": {"type": "string", "enum": list(EXPRESSIONS), "description": "表情。数秒で戻る"},
    },
}
TOOL: ToolParam = {"name": NAME, "description": DESCRIPTION, "input_schema": SCHEMA}

# For a voice that moves the creature itself (Nova Sonic): the same tool, as its own.
OWN = _description("自分の")
# And one by which Nova Sonic finds out how things are with its body, which moves by itself whoever else moves it:
# nothing can be written into its conversation without its answering aloud, but what a tool it called comes back
# with, it knows. What comes back is what has happened since it was last told, as it was written down, and how
# things are now (Talk.seen).
# The description says what it is asked in the words it is asked in (where it is, what it is doing): one that spoke
# of "how things are with the room" instead was called in one conversation of three. By the description alone it
# calls the tool when asked what it was doing before, and when asked what it is doing now it makes something up
# (which its body is then moved to match): its instructions say to look first (LOOKS). So told, it looks when asked
# what it is doing, was doing, or where it is, and not when asked something else.
LOOK = "look_around"
LOOKING = "自分の体がいま部屋のどこにいて、何をしているか、少し前から部屋で何が起きたかを確かめる。"
LOOKS = f"体は、話していないときも自分で動いている。いま何をしているか、さっきまで何をしていたかを聞かれたら、答える前に {LOOK} で確かめる。"
# What it does, and the places, in what is told of it (Body.told, now): a record for the models to
# read, not words for them to say, and so in English, as the tool's own names are.
DID = {
    "tea": "make tea",
    "browse": "pick a book",
    "read": "read a book",
    "doze": "doze",
    "look": "look out",
    "write": "write",
    "research": "look something up",
    "face": "be right in front of the user",
}
AT = {"kitchen": "the kitchen", "shelf": "the bookshelf", "sofa": "the sofa", "window": "the window", "desk": "the desk", "front": "right in front of the user"}
assert set(DID) == set(WHERE) and set(AT) == set(PLACES), "something it does, or somewhere it goes, has no name in the record"

# For the voice models: that they have a body, and what it can do. They move it by saying so; nothing else is asked of them.
_ROOM = (
    "\n- あなたは小さな部屋に住む生きもので、相手からはその姿が見えている。部屋には"
    + "、".join(place["name"] for key, place in PLACES.items() if key != "front")
    + "がある。"
    + "、".join(label for key, place in PLACES.items() for act, label in place["acts"].items() if act != "research" and key != "front")
    + "は本当にできるので、頼まれたり、したくなったりしたら、そう言えばよい（「お茶淹れてくるね」）。"
)
BODY = _ROOM + "体は言葉に合わせてひとりでに動くので、動き方は説明しない。"
# The same, for a voice that moves itself as well (what it names is done as it says; Haiku adds what it left unnamed).
BODY_TOOL = _ROOM + "体は do_action で動かす。何かをしに行くと言うとき、気持ちがはっきり動いたときに、黙って呼ぶ。呼んでも話は止めない。動き方は説明しない。"


def event(given) -> dict | None:
    """What the body is to do (Body.move), from what the model asked for: only names the page knows, and None for nothing at all."""
    if isinstance(given, str):
        try:
            given = json.loads(given or "{}")
        except ValueError:
            return None
    if not isinstance(given, dict):
        return None
    known = {"do": ACTS, "expression": EXPRESSIONS}
    out = {key: given[key] for key, names in known.items() if isinstance(given.get(key), str) and given[key] in names}
    if out.get("expression") == "neutral":
        del out["expression"]  # no face named: it goes back to this by itself
    return {"type": "character", **out} if out else None


_DIRECTOR = """あなたは、音声会話の相手（assistant）が部屋の中でどう体を動かすかを決める係です。assistant は部屋に住む小さな生きもので、話し相手（user）からはその姿が見えています。

会話の最後のやりとりを読み、assistant の発言に合う動きを do_action で指定してください。
- 発言が何かをしに行くと言っているときだけ、することを指定する（「お茶淹れてくるね」なら tea、「ちょっと寝るね」なら doze、「そっちに行くね」なら face）。
- 最後の assistant の発言そのものに気持ちがはっきり出ているときだけ、表情を付ける（喜んでいる、驚いている、眠そう）。それより前の発言の気持ちは引きずらない。
- 合う動きがなければ、何も指定せずに呼ぶ。ふつうの受け答えには何も指定しない。迷ったら指定しない。"""


async def direct(turns: list[dict]) -> dict | None:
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
        system=_DIRECTOR,
        messages=[{"role": "user", "content": "会話:\n" + "\n".join(lines)}],
        tools=[TOOL],
        tool_choice={"type": "tool", "name": NAME},
        thinking={"type": "disabled"},
    )
    call = next((block for block in response.content if block.type == "tool_use"), None)
    return event(call.input) if call else None


class Director:
    """Asks ``direct`` after each thing the voice says, one question at a time: what comes in meanwhile is asked next,
    the latest only. ``send(event)`` is given what it answers. ``await close()`` when the conversation is over: the question
    being asked is the conversation's, and is not left to go on after it."""

    def __init__(self, send) -> None:
        self.send, self.busy = send, False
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
                began = time.monotonic()
                try:
                    moved = await direct(recent)
                except Exception as error:  # noqa: BLE001 - the conversation goes on without it
                    print(f"  (the creature was not moved: {error})", flush=True)
                    moved = None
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


HUB, NEAR, SPEED = PLAN["hub"], PLAN["near"], PLAN["speed"]
SITTING = {"read", "doze", "write", "research"}
QUIET = 15.0  # seconds of quiet after which what it does next is its own to choose again
FACE = 4.0  # seconds a face lasts


def route(start: dict, place: str) -> list[dict]:
    """The way from where it stands to a place: by the middle of the room, unless the place is close (as web/src/room/scene.ts works it out too)."""
    target = PLACES[place]
    near = ((target["i"] - start["i"]) ** 2 + (target["j"] - start["j"]) ** 2) ** 0.5 < NEAR
    return [{"i": start["i"], "j": start["j"]}] + ([] if near else [HUB]) + [{"i": target["i"], "j": target["j"]}]


def along(points: list[dict], walked: float) -> tuple[dict, bool]:
    """Where one is, ``walked`` tiles along ``points``, and whether that is the end."""
    for a, b in itertools.pairwise(points):
        length = ((b["i"] - a["i"]) ** 2 + (b["j"] - a["j"]) ** 2) ** 0.5
        if walked < length:
            k = walked / length
            return {"i": a["i"] + (b["i"] - a["i"]) * k, "j": a["j"] + (b["j"] - a["j"]) * k}, False
        walked -= length
    return dict(points[-1]), True


def long(points: list[dict]) -> float:
    return sum(((b["i"] - a["i"]) ** 2 + (b["j"] - a["j"]) ** 2) ** 0.5 for a, b in itertools.pairwise(points))


# What happens to the creature, each with when. Nothing else is kept of it (Body), and these are kept with what is
# said, in the conversation's one history (transcript.py).
@dataclasses.dataclass(frozen=True)
class Did:
    """It takes something up, which is done at one place (WHERE): it goes there, or is there. ``why``: of its own
    accord (whim), for ``stay`` seconds once it is there; because the voice said so, or named it (said); or because
    the expert is asked something (asked)."""

    at: float
    act: str
    why: str
    stay: float = 0.0

    @property
    def place(self) -> str:
        return WHERE[self.act]


@dataclasses.dataclass(frozen=True)
class Faced:
    at: float
    expression: str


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


Happened = Did | Faced | Heard | Said | Asked


@dataclasses.dataclass(frozen=True)
class Walk:
    """Where it is going, or is: from ``start``, set off at ``began``, to do what ``did`` says there."""

    start: dict
    began: float
    did: Did

    def here(self, now: float) -> tuple[dict, bool]:
        return along(route(self.start, self.did.place), (now - self.began) * SPEED)

    def there(self) -> float:
        """When it gets there."""
        return self.began + long(route(self.start, self.did.place)) / SPEED


class Body:
    """The creature as a conversation's pages see it (everyone in a room, the same): where it is and what it does,
    decided here and told to every page.

    All that is kept is what has happened to it, in order: what it took up and why, the faces it made, when it was
    spoken to and spoke, when the expert was asked. Where it is, what it is doing, what face it has, how long the
    talk has been quiet and what it should do next are all worked out from that, whenever they are asked. It is kept
    in ``history``, which is the conversation's where there is one: what is said is in it too, and is passed over here.

    It is always at something somewhere, or on its way there. What gives it something to do: its own life (``live``);
    a question with the expert (the desk); and what the voice's words or the voice itself ask for (``move``). They
    differ only in how long it stays at it: a whim for a while, the others until the talk has been quiet a while,
    after which either is left for a whim. Being spoken to and speaking move it nowhere: it talks from wherever it
    is, whatever it is doing, and comes to the front only when that is what it was asked to do.

    A walk is told to the pages as where it began, where it goes and how long ago it began: they work out the rest by
    the same rules (route, SPEED), so the creature is in the same place on all of them, and a page that comes in late
    is told the same.
    """

    def __init__(self, send, history: list, note=None) -> None:  # (the conversation's history: what is not the creature's is passed over)
        # ``note(line, why)``: what it took up, in words, as it does (``why``: Did's).
        self.send, self.history, self.note = send, history, note or (lambda line, why: None)
        self.history.append(Did(time.monotonic(), "read", "whim", 4.0))  # it begins there, reading

    # ---- what the history says

    def walk(self) -> Walk:
        """The walk it is on, or has ended. Something else to do at the place it is at, or is going to, is no new
        walk: the one there is goes on."""
        walk: Walk | None = None
        for event in self.history:
            if not isinstance(event, Did):
                continue
            if walk is None:  # where it begins
                walk = Walk({"i": PLACES[event.place]["i"], "j": PLACES[event.place]["j"]}, event.at, event)
            elif event.place == walk.did.place:
                walk = dataclasses.replace(walk, did=event)
            else:
                walk = Walk(walk.here(event.at)[0], event.at, event)
        assert walk
        return walk

    def arrived(self) -> bool:
        return self.walk().here(time.monotonic())[1]

    def expression(self, now: float) -> tuple[str, float]:
        """Its face, and for how long yet."""
        last = next((event for event in reversed(self.history) if isinstance(event, Faced)), None)
        left = last.at + FACE - now if last else 0.0
        return (last.expression, left) if last and left > 0 else ("neutral", 0.0)

    @property
    def thinking(self) -> bool:
        return next((event.on for event in reversed(self.history) if isinstance(event, Asked)), False)

    def talked(self) -> float:
        """When the talk last was: the last word heard, the end of the voice's own words, what was done on its
        account. (Nothing yet: when the room began.)"""
        last, until = next(event.at for event in self.history if isinstance(event, Did)), 0.0
        for event in self.history:
            if isinstance(event, Said):
                until = max(until, event.at) + event.seconds
            if isinstance(event, (Heard, Said, Asked)) or (isinstance(event, Did) and event.why != "whim"):
                last = event.at
        return max(last, until)

    def state(self) -> dict:
        now = time.monotonic()
        walk, (expression, left) = self.walk(), self.expression(now)
        return {
            "type": "character.state",
            "from": walk.start,
            "to": walk.did.place,
            "elapsed": round(now - walk.began, 3),
            "act": walk.did.act,
            "why": walk.did.why,
            "expression": expression,
            "expression_left": round(left, 2),
        }

    def now(self) -> str:
        """Where it is and what it does, in words."""
        walk = self.walk()
        if walk.here(time.monotonic())[1]:
            return f"at {AT[walk.did.place]}; doing: {DID[walk.did.act]}"
        return f"walking to {AT[walk.did.place]}; to do there: {DID[walk.did.act]}"

    @staticmethod
    def told(did: Did, before: Did | None) -> str:
        """What it took up, in words (``before``: what it was doing till then; None: it is where it was to begin with)."""
        if before is None:
            return f"the creature was at {AT[did.place]}, to {DID[did.act]}"
        if did.why == "asked":
            return "the creature headed to the desk to look something up while the expert's answer is waited for"
        if did.place == before.place:
            line = f"the creature decided to {DID[did.act]}"
        else:
            line = "the creature headed right in front of the user" if did.act == "face" else f"the creature headed to {AT[did.place]} to {DID[did.act]}"
        return f"{line}, of its own accord" if did.why == "whim" else line

    def taken(self) -> list[tuple[Did, str]]:
        """All it has taken up, each with what that was in words."""
        lines: list[tuple[Did, str]] = []
        before: Did | None = None
        for event in self.history:
            if isinstance(event, Did):
                lines.append((event, self.told(event, before)))
                before = event
        return lines

    # ---- what happens

    async def _took(self, act: str, why: str, stay: float = 0.0) -> None:
        did, before = Did(time.monotonic(), act, why, stay), self.walk().did
        self.history.append(did)
        self.note(self.told(did, before), why)
        await self.send(self.state())

    async def live(self) -> None:
        """Its own life, while the room lasts, talk or no talk: something to do somewhere else, a while, and again.
        What it took up on the talk's account it stays at until the talk has been quiet a while."""
        while True:
            await asyncio.sleep(0.5)
            now, walk = time.monotonic(), self.walk()
            due = now >= walk.there() + walk.did.stay if walk.did.why == "whim" else walk.here(now)[1] and not self.thinking and now - self.talked() > QUIET
            if not due:
                continue
            acts = [act for act, place in WHERE.items() if place not in ("front", walk.did.place) and act != "research"]
            await self._took(random.choice(acts), "whim", 10 + random.random() * 6)

    def heard(self) -> None:
        """A person speaks. It goes on with what it is doing: it talks from wherever it is, whatever it is at."""
        self.history.append(Heard(time.monotonic()))

    def said(self, text: str) -> None:
        """The voice speaks, for about as long as the words take. That moves it nowhere either."""
        self.history.append(Said(time.monotonic(), len(text) * 0.13))

    async def asking(self, on: bool) -> None:
        """A question is with the expert: to the desk, where it stays through the answer, until something else is
        asked of it or the talk has been quiet a while (live)."""
        if on == self.thinking:
            return
        self.history.append(Asked(time.monotonic(), on))
        if on:
            await self._took("research", "asked")

    async def move(self, event: dict) -> None:
        """What the voice's words, or the voice itself, ask for (``event``): something to do, which is done at its
        place, and a face. The same whichever asked: either way it is what the voice meant to do. What it is doing
        already on the talk's account is nothing new; what it was at as a whim is, from now on, what it said it
        would do, and it stays at it as long."""
        if event.get("expression"):
            self.history.append(Faced(time.monotonic(), event["expression"]))
        act, did = event.get("do"), self.walk().did
        if act and (act != did.act or did.why == "whim"):
            await self._took(act, "said")
        else:
            await self.send(self.state())
