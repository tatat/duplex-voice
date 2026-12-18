"""The fast model reads over the voice's shoulder for what it should have asked the expert and did not."""

from __future__ import annotations

import re

from .. import llm
from ..transcript import plain
from .prompts import REPORT, WATCH

_WAITING = re.compile(r"待|聞い|調べ|確認|考え|探し")  # what a voice that says it is waiting for the expert says


async def unasked(turns: list[dict]) -> tuple[str, str]:
    """What the voice should have asked the expert in its last exchange and did not, by the fast model: which of the
    two it is (A: it said it was asking; B: it let the user's question go by) and the question; ("", "") for nothing.

    ``turns``: the last few, {role, text, asked?}, asked being what the expert was asked for an assistant's turn.
    """

    def line(turn: dict) -> str:
        asked = "".join(f"［裏の係に聞いた: {one['question']}］" for one in turn.get("asked") or [])
        return f"{turn['role']}: {turn['text']}{asked}"

    last = max((index for index, turn in enumerate(turns) if turn["role"] == "user"), default=0)
    before, after = "\n".join(line(turn) for turn in turns[:last]), "\n".join(line(turn) for turn in turns[last:])
    response = await llm.client().messages.create(
        model=llm.FAST,
        max_tokens=1000,
        system=WATCH,
        messages=[
            {"role": "user", "content": (f"その前:\n{before}\n\n" if before else "") + f"最後のやりとり:\n{after}\n\nいま裏の係に聞いている最中の質問: なし"}
        ],
        tools=[REPORT],
        tool_choice={"type": "tool", "name": "report"},
        thinking={"type": "disabled"},
    )
    call = next((block for block in response.content if block.type == "tool_use"), None)
    kind, question = (call.input.get("kind"), str(call.input.get("question") or "").strip(" 　\"'「」『』")) if call else ("", "")
    if kind not in ("A", "B") or (kind == "A" and (turns[-1].get("asked") or not _WAITING.search(turns[-1]["text"]))):
        if question:
            print(f"  (the watcher's {kind} not taken up: {question})", flush=True)
        return "", ""  # the fast model alone takes too much for a promise: the voice must have said it in so many words
    return (kind, question) if len(plain(question)) > 3 else ("", "")  # now and then, for nothing, a pair of quotation marks
