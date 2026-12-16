"""The creature in the page's room. Where it is and what it does is decided here, whichever model does the talking,
and the pages are told (Body): they draw it, and decide nothing.

What it goes and does on its words is the fast model's to say: after each thing the voice says, Haiku reads the last
few turns and names something to do, and a face, or nothing (Director). The voice models are given no
tool for it, so that their timing stays their own (but for Nova Sonic, where asked: SPEC).

The places, what can be done at each, and the faces are the page's own (room.json, which the page is built with), read
here so that the tool offers exactly what the page can draw. A call becomes one event, ``{"type": "character", ...}``,
which moves the body (Body.move). What happens to the body is also written down, a line at a time, for whoever
is given ``note``: the voice is told it when it looks around, and what it did on its words is kept with the conversation.
"""

from __future__ import annotations

import asyncio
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

# For Nova Sonic, when it moves the creature itself (--sonic-body sonic, both): the same tool, as its own.
SPEC = {"toolSpec": {"name": NAME, "description": _description("自分の"), "inputSchema": {"json": json.dumps(SCHEMA, ensure_ascii=False)}}}
# And one by which it finds out how things are around it (--sonic-body both), its body being moved by others too:
# nothing can be written into its conversation without its answering aloud, but what a tool it called comes back
# with, it knows. What comes back is what has happened since it was last told, as it was written down, and how
# things are now (Session.seen).
# It is told of the tool by this description alone, and in Japanese: so told, it calls it when it is asked about
# itself; told in English, or told when to call it, it did not, or called it at every turn. The description says
# what it is asked in the words it is asked in (where it is, what it is doing): one that spoke of "how things are
# with the room" instead was called in one conversation of three.
LOOK = "look_around"
SPEC_LOOK = {
    "toolSpec": {
        "name": LOOK,
        "description": "自分の体がいま部屋のどこにいて、何をしているか、少し前から部屋で何が起きたかを確かめる。",
        "inputSchema": {"json": json.dumps({"type": "object", "properties": {}})},
    }
}
# What it is doing, in the words the voice is told: the places' own, and what it does wherever it is.
DOING = {act: label for place in PLACES.values() for act, label in place["acts"].items()} | {
    "face": "相手と話している",
    "listen": "相手の話を聞いている",
    "stand": "立っている",
}

# For the voice models: that they have a body, and what it can do. They move it by saying so; nothing else is asked of them.
BODY = (
    "\n- あなたは小さな部屋に住む生きもので、相手からはその姿が見えている。部屋には"
    + "、".join(place["name"] for key, place in PLACES.items() if key != "front")
    + "がある。"
    + "、".join(label for key, place in PLACES.items() for act, label in place["acts"].items() if act != "research" and key != "front")
    + "は本当にできるので、頼まれたり、したくなったりしたら、そう言えばよい（「お茶淹れてくるね」）。"
    "体は言葉に合わせてひとりでに動くので、動き方は説明しない。"
)
# The same, for a voice that moves itself.
BODY_TOOL = BODY.replace(
    "体は言葉に合わせてひとりでに動くので、動き方は説明しない。",
    "体は do_action で動かす。何かをしに行くと言うとき、気持ちがはっきり動いたときに、黙って呼ぶ。呼んでも話は止めない。動き方は説明しない。",
)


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
        self.next: tuple[list[dict], int | None] | None = None  # what was said meanwhile, to be looked at next
        self.of: int | None = None  # which turn what is being sent was asked about, as whoever asked numbers them
        self.asking: asyncio.Task | None = None
        self.closed = False

    def said(self, turns: list[dict], of: int | None = None) -> None:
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

    async def _run(self, asked: tuple[list[dict], int | None] | None) -> None:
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
QUIET = 15.0  # seconds of quiet after which it goes back to its own life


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


class Body:
    """The creature as a conversation's pages see it (everyone in a room, the same): where it is and what it does,
    decided here and told to every page.

    A walk is told as where it began, where it goes and how long ago it began: the pages work out the rest by the
    same rules (route, SPEED), so the creature is in the same place on all of them, and a page that comes in late is
    told the same. What moves it: its own life when nobody talks; a person speaking (it turns to us), the voice
    speaking (to the front), a question with opus (to the desk); and what the voice's words or the voice itself ask
    for (``move``).
    """

    def __init__(self, send, note=None) -> None:
        # ``note(line, kept)``: what happens to it, as it happens; ``kept``: something it did on the conversation's
        # account, which belongs with what was said.
        self.send, self.note = send, note or (lambda line, kept: None)
        sofa = PLACES["sofa"]
        self.start = {"i": sofa["i"], "j": sofa["j"]}  # where the current walk began, or where it stands
        self.place: str | None = None  # where it is going (or is): None, standing where it stopped
        self.began = time.monotonic()
        # life: busy with itself; talk: in a conversation; think: at the desk while opus answers;
        # away: gone to do what it said it would, and talking from there
        self.act, self.mode = "read", "life"
        self.expression, self.expression_until = "neutral", 0.0
        self.last_talk, self.talk_until, self.thinking = 0.0, 0.0, False

    # Where it is now, and the state as the pages are told it.
    def _here(self) -> tuple[dict, bool]:
        if self.place is None:
            return dict(self.start), True
        return along(route(self.start, self.place), (time.monotonic() - self.began) * SPEED)

    def arrived(self) -> bool:
        return self._here()[1]

    def state(self) -> dict:
        now = time.monotonic()
        return {
            "type": "character.state",
            "from": self.start,
            "to": self.place,
            "elapsed": round(now - self.began, 3),
            "act": self.act,
            "mode": self.mode,
            "expression": self.expression if now < self.expression_until else "neutral",
            "expression_left": round(max(0.0, self.expression_until - now), 2),
        }

    def now(self) -> str:
        """Where it is and what it does, in words."""
        if self.place is not None:
            name = PLACES[self.place]["name"]
            if self.arrived():
                return f"{name}にいる。していること：{DOING[self.act]}"
            return f"{name}へ歩いている途中。着いたらすること：{DOING[self.act]}"
        # Standing where it stopped: at a place, if it had got to one.
        here = self.start
        at = next((p["name"] for p in PLACES.values() if abs(p["i"] - here["i"]) + abs(p["j"] - here["j"]) < 0.05), "部屋の中ほど")
        return f"{at}にいる。していること：{DOING[self.act]}"

    async def _tell(self) -> None:
        await self.send(self.state())

    async def _go(self, place: str, act: str, mode: str) -> None:
        here, _ = self._here()
        self.start, self.place, self.began, self.act, self.mode = here, place, time.monotonic(), act, mode
        await self._tell()

    async def _stop(self, act: str, mode: str) -> None:
        here, _ = self._here()
        self.start, self.place, self.began, self.act, self.mode = here, None, time.monotonic(), act, mode
        await self._tell()

    def _at(self, place: str) -> bool:
        return self.place == place

    async def live(self) -> None:
        """Its own life, while the room lasts: a place, something to do there, a while, and again; and back to
        that once the talk has been quiet a while."""
        next_at = time.monotonic() + 4
        while True:
            await asyncio.sleep(0.5)
            now = time.monotonic()
            if self.mode != "life" and not self.thinking and now - self.last_talk > QUIET and now > self.talk_until:
                self.note("話が途切れたので、自分のことに戻った", False)
                await self._stop("stand", "life")
                next_at = now + 1
            if self.mode != "life" or now < next_at or not self.arrived():
                continue
            places = [k for k in PLACES if k != "front" and not (self._at(k) and self.arrived())]
            place = random.choice(places)
            act = random.choice([a for a in PLACES[place]["acts"] if a != "research"])
            self.note(f"ひとりでに、{self._going(act)}", False)
            await self._go(place, act, "life")
            walk = len(route(self.start, place))  # roughly: it sets off now and stays a while once there
            next_at = now + 3 * walk + 5 + random.random() * 6

    # What goes on in the conversation.
    async def heard(self) -> None:
        """A person speaks: it stops what it is doing and turns to us, where it is."""
        self.last_talk = time.monotonic()
        if self.mode in ("life", "away"):
            self.note(f"話しかけられて、{self._leaving()}立ち止まった", False)
            await self._stop("listen", "talk")

    async def said(self, text: str) -> None:
        """The voice speaks: to the front (unless a question is still with opus, or it has gone to do something)."""
        now = time.monotonic()
        self.last_talk = now
        self.talk_until = max(self.talk_until, now) + len(text) * 0.13
        if self.thinking or self.mode == "away":
            return
        if self.mode == "talk" and self._at("front"):
            return
        self.note("話すために、相手のすぐ前へ向かった", False)
        await self._go("front", "face", "talk")

    async def asking(self, on: bool) -> None:
        """A question is with opus: to the desk, until the answer is said."""
        if on == self.thinking:
            return
        self.thinking = on
        self.last_talk = time.monotonic()
        if on:
            self.note("裏の係の答えを待つあいだ、机で調べものをすることにした", False)
            await self._go("desk", "research", "think")

    def _leaving(self) -> str:
        """What it stops when it is spoken to, in words to go before "立ち止まった"."""
        if self.place is not None and not self.arrived():
            return f"{PLACES[self.place]['name']}へ向かうのをやめて"
        return f"{DOING[self.act]}のをやめて" if self.act in WHERE and self.act != "face" else ""

    def _going(self, act: str) -> str:
        return "相手のすぐ前へ向かった" if act == "face" else f"{DOING[act]}ため、{PLACES[WHERE[act]]['name']}へ向かった"

    async def move(self, event: dict, own: bool = False) -> None:
        """What the voice's words, or the voice itself (``own``), ask for (``event``): something to do, which is
        done at its place, and a face."""
        if event.get("expression"):
            self.expression, self.expression_until = event["expression"], time.monotonic() + 4
        act = event.get("do")
        if act and not (WHERE[act] == self.place and act == self.act):  # else what it is doing already: left as it is
            place, by = WHERE[act], "自分で決めて" if own else "言ったことに合わせて体が動き"
            self.last_talk = time.monotonic()
            if place == self.place:
                # Where it is, or is on its way to: something else to do there, and its own to be at from now on, as
                # if it had set out for it (think: once the answer is said, it stays). The walk goes on as it was.
                self.act, self.mode = act, "talk" if place == "front" else "away"
                self.note(f"{by}、{DOING[act]}ことにした", True)
            else:
                self.note(f"{by}、{self._going(act)}", True)
                await self._go(place, act, "talk" if place == "front" else "away")
                return
        await self._tell()
