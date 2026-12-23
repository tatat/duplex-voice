"""The fast model reads over the voice's shoulder for what it should have asked the expert and did not."""

from __future__ import annotations

import re
from typing import cast

from anthropic.types import ToolParam

from .. import llm
from ..transcript import plain
from .prompts import REPORT, WATCH, WATCH_PAGES, WATCH_PAGES_WORDING

_WAITING = re.compile(r"待|聞い|調べ|確認|考え|探し")  # what a voice that says it is waiting for the expert says
_PASSED = re.compile(r"待|頼|お願い|伝え")  # what a voice that says it has asked for its page to be changed says


def joined(turns: list[dict]) -> list[dict]:
    """The turns with what the assistant said one after another as one.

    What the voice says is kept as several turns where something was written in the chat or attached in between
    (``Transcript.note``). To this reader they are one answer: read apart, the last of them alone would be "the
    assistant's last words", and a question the voice answered before them would look let go by."""
    out: list[dict] = []
    for turn in turns:
        if out and turn["role"] == out[-1]["role"] == "assistant":
            asked = [*(out[-1].get("asked") or []), *(turn.get("asked") or [])]
            out[-1] = {**out[-1], "text": f"{out[-1]['text']} {turn['text']}", **({"asked": asked} if asked else {})}
        else:
            out.append(dict(turn))
    return out


def _watch(pages: bool) -> tuple[str, ToolParam]:
    """What the fast model is told, and the tool it reports by: with C where pages are written in the conversation."""
    if not pages:
        return WATCH, REPORT
    told = WATCH.replace("次の A か B に", "次の A、B、C のどれかに").replace("\n\nA のときは", f"\n{WATCH_PAGES}A のときは")
    told = told.replace("\n当たらないときは", f"{WATCH_PAGES_WORDING}\n当たらないときは")
    kind = {"type": "string", "enum": ["none", "A", "B", "C"], "description": "A、B、C のどれかに当たればそれ、どれでもなければ none"}
    schema = dict(REPORT["input_schema"])
    described = "裏の係に聞くべきなのに聞かれていない質問、または作る係に頼むべきなのに頼まれていない頼みを知らせる。なければ question を空にする。"
    return told, {**REPORT, "description": described, "input_schema": {**schema, "properties": {**cast(dict, schema["properties"]), "kind": kind}}}


async def unasked(turns: list[dict], pages: bool) -> tuple[str, str]:
    """What the voice should have asked for in its last exchange and did not, by the fast model: which it is (A: it
    said it was asking the expert; B: it let the user's question go by; C, with ``pages``: it said it had asked for
    its body and place to be changed) and the question or the request; ("", "") for nothing.

    ``turns``: the last few, {role, text, asked?}, asked being what the expert was asked for an assistant's turn.
    ``pages``: pages are written in this conversation, and nothing was asked of their writer for the user's last turn.
    """

    turns = joined(turns)
    told, report = _watch(pages)

    def line(turn: dict) -> str:
        asked = "".join(f"［裏の係に聞いた: {one['question']}］" for one in turn.get("asked") or [])
        return f"{turn['role']}: {turn['text']}{asked}"

    last = max((index for index, turn in enumerate(turns) if turn["role"] == "user"), default=0)
    before, after = "\n".join(line(turn) for turn in turns[:last]), "\n".join(line(turn) for turn in turns[last:])
    response = await llm.client().messages.create(
        model=llm.FAST,
        max_tokens=1000,
        system=told,
        messages=[
            {
                "role": "user",
                "content": (f"その前:\n{before}\n\n" if before else "")
                + f"最後のやりとり:\n{after}\n\nいま裏の係に聞いている最中の質問: なし"
                + ("\nuser の最後の発言を、体と場所を作る係に頼んだか: いいえ" if pages else ""),
            }
        ],
        tools=[report],
        tool_choice={"type": "tool", "name": "report"},
        thinking={"type": "disabled"},
    )
    call = next((block for block in response.content if block.type == "tool_use"), None)
    kind, question = (call.input.get("kind"), str(call.input.get("question") or "").strip(" 　\"'「」『』")) if call else ("", "")
    promised = {"A": _WAITING, "C": _PASSED}.get(str(kind))
    if (
        kind not in ("A", "B", "C" if pages else "B")
        or (promised and not promised.search(turns[-1]["text"]))
        or (kind == "A" and turns[-1].get("asked"))
        or (kind == "C" and turns[-1]["role"] != "assistant")
    ):
        if question:
            print(f"  (the watcher's {kind} not taken up: {question})", flush=True)
        return "", ""  # the fast model alone takes too much for a promise: the voice must have said it in so many words
    # (A request for the page may be a word or two: 「猫にして」.)
    return (kind, question) if len(plain(question)) > (1 if kind == "C" else 3) else ("", "")  # now and then, for nothing, a pair of quotation marks
