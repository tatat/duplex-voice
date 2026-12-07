"""The creature in the page's room, moved by the fast model: after each thing the voice says, Haiku reads the last
few turns and names a place, something to do there, and a face, or nothing (Director). The voice models are given no
tool for it: their timing stays their own.

The places, what can be done at each, and the faces are the page's own (web/room.json), read here so that the tool
offers exactly what the page can draw. A call becomes one event for the pages, ``{"type": "character", ...}``
(web/room.js, roomEvent).
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from . import llm

PLAN = json.loads((Path(__file__).parent / "web" / "room.json").read_text())
PLACES: dict = PLAN["places"]
EXPRESSIONS: dict = PLAN["expressions"]
ACTS = sorted({act for place in PLACES.values() for act in place["acts"]})

NAME = "move_self"


def _where() -> str:
    lines = []
    for key, place in PLACES.items():
        acts = "、".join(f"{act}（{label}）" for act, label in place["acts"].items())
        lines.append(f"{key}: {place['name']}" + (f"。できること: {acts}" if acts else ""))
    return "\n".join(lines)


def _description(whose: str) -> str:
    return (
        f"部屋の中にいる{whose}体を動かす。行き先、そこですること、表情を、合うものだけ指定する。何もしないなら何も指定しない。\n場所:\n" + _where()
        + "\n表情: " + "、".join(f"{key}（{label}）" for key, label in EXPRESSIONS.items())
    )


DESCRIPTION = _description("assistant の")
SCHEMA = {
    "type": "object",
    "properties": {
        "go": {"type": "string", "enum": list(PLACES), "description": "行き先"},
        "do": {"type": "string", "enum": ACTS, "description": "行き先（指定しないなら今いる場所）ですること"},
        "expression": {"type": "string", "enum": list(EXPRESSIONS), "description": "表情。数秒で戻る"},
    },
}
TOOL = {"name": NAME, "description": DESCRIPTION, "input_schema": SCHEMA}

# For Nova Sonic, when it moves the creature itself (--sonic-body sonic): the same tool, as its own.
SPEC = {"toolSpec": {"name": NAME, "description": _description("自分の"), "inputSchema": {"json": json.dumps(SCHEMA, ensure_ascii=False)}}}

# For the voice models: that they have a body, and what it can do. They move it by saying so; nothing else is asked of them.
BODY = (
    "\n- あなたは小さな部屋に住む生きもので、相手からはその姿が見えている。部屋には"
    + "、".join(place["name"] for key, place in PLACES.items() if key != "front")
    + "がある。"
    + "、".join(label for place in PLACES.values() for act, label in place["acts"].items() if act != "research")
    + "は本当にできるので、頼まれたり、したくなったりしたら、そう言えばよい（「お茶淹れてくるね」）。"
    "体は言葉に合わせてひとりでに動くので、動き方は説明しない。"
)
# The same, for a voice that moves itself.
BODY_TOOL = BODY.replace(
    "体は言葉に合わせてひとりでに動くので、動き方は説明しない。",
    "体は move_self で動かす。何かをしに行くと言うとき、気持ちがはっきり動いたときに、黙って呼ぶ。呼んでも話は止めない。動き方は説明しない。",
)


def event(given) -> dict | None:
    """What the pages are told, from what the model asked for: only names the page knows, and None for nothing at all."""
    if isinstance(given, str):
        try:
            given = json.loads(given or "{}")
        except ValueError:
            return None
    if not isinstance(given, dict):
        return None
    out = {}
    if given.get("go") in PLACES:
        out["go"] = given["go"]
    if given.get("do") in ACTS:
        out["do"] = given["do"]
    if given.get("expression") in EXPRESSIONS:
        out["expression"] = given["expression"]
    if out.get("expression") == "neutral" and len(out) == 1:
        return None  # the face goes back to this by itself
    return {"type": "character", **out} if out else None


_DIRECTOR = """あなたは、音声会話の相手（assistant）が部屋の中でどう体を動かすかを決める係です。assistant は部屋に住む小さな生きもので、話し相手（user）からはその姿が見えています。

会話の最後のやりとりを読み、assistant の発言に合う動きを move_self で指定してください。
- 発言が何かをしに行くと言っているときだけ、行き先とすることを指定する（「お茶淹れてくるね」なら kitchen と tea、「ちょっと寝るね」なら sofa と doze）。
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
        said = said[max(0, start - 1):]
    lines = [f"{'user' if t['role'] == 'user' else 'assistant'}: {t['text'].strip()}" for t in said[-4:]]
    if not lines:
        return None
    response = await llm.client().messages.create(
        model=llm.FAST,
        max_tokens=120,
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
    the latest only. ``send(event)`` tells the pages."""

    def __init__(self, send) -> None:
        self.send, self.busy, self.next = send, False, None

    def said(self, turns: list[dict]) -> None:
        recent = [{"role": t["role"], "text": t.get("text", "")} for t in turns[-6:]]
        if self.busy:
            self.next = recent
            return
        self.busy = True
        task = asyncio.ensure_future(self._run(recent))
        task.add_done_callback(lambda done: done.cancelled() or done.exception())  # the conversation may end first

    async def _run(self, recent: list[dict]) -> None:
        try:
            while recent:
                began = time.monotonic()
                try:
                    moved = await direct(recent)
                except Exception as error:  # noqa: BLE001 - the conversation goes on without it
                    print(f"  (the creature was not moved: {error})", flush=True)
                    moved = None
                if moved:
                    print(f"  {time.monotonic() - began:5.2f} s  [move] {json.dumps({k: v for k, v in moved.items() if k != 'type'}, ensure_ascii=False)}", flush=True)
                    await self.send(moved)
                recent, self.next = self.next, None
        finally:
            self.busy = False
