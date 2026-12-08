"""The conversation as it is kept: turns ({role, text, ...}), and how they are shown to whoever reads them."""

from __future__ import annotations

import json
import os
import re

from .prompts import TOOL

REMEMBERED = 60  # turns of the conversation a new stream is told of, word for word, at most

_MARKS = re.compile(r"[\s、。，．,.!?！？「」・]+")


def plain(text: str) -> str:
    """A text to look a name up in: no marks or spaces, and its katakana as hiragana."""
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in _MARKS.sub("", text)).lower()


def same(one: str, other: str) -> bool:
    """Whether two hearings say the same, punctuation aside."""
    return _MARKS.sub("", one) == _MARKS.sub("", other)


def both(turn: dict) -> str:
    """A turn as it is shown to a reader of the transcript: where the two recognizers heard the user differently, both hearings.

    Neither is the better one throughout: on names and unusual words each fails in its own way, and one often has what the other lost.
    """
    sonic, heard = turn.get("sonic", "").strip(), turn.get("heard", "").strip()
    if sonic and heard and not same(sonic, heard):
        return f"{sonic}（別の聞き取り: {heard}）"
    return (sonic or heard or turn["text"]).strip()


def seeded() -> list[dict]:
    """A conversation to begin from, for trying things out: DUPLEX_SONIC_SEED names a JSON list of {role, text, asked?}."""
    path = os.environ.get("DUPLEX_SONIC_SEED")
    turns = json.loads(open(path, encoding="utf-8").read()) if path else []
    for index, turn in enumerate(turns):
        if turn["role"] == "user":
            turn.update(sonic=turn["text"], heard="", close=0.0, id=index + 1)
    return turns


def script(history: list[dict]) -> str:
    """The conversation so far as one script, for the instructions: who said what, and what the expert was asked and answered.

    The API's own history has two voices and nothing else; told that way, a new stream sees
    questions answered offhand, and takes to answering offhand.
    """
    lines = []
    for turn in history:
        if turn["role"] == "user":
            lines.append(f"<user>{turn['text']}</user>")
            continue
        for asked in turn.get("asked") or []:
            lines.append(f'<tool_use name="{TOOL}">{json.dumps({"question": asked["question"]}, ensure_ascii=False)}</tool_use>')
            lines.append(f'<tool_result>{json.dumps({"answer": asked["answer"]}, ensure_ascii=False)}</tool_result>')
        lines.append(f"<assistant>{turn['text']}</assistant>")
    return ("\n\nこの会話の、ここまでの記録。assistant があなた。tool_use と tool_result は、あなたが裏の係に聞いたことと、届いた答え。"
            "記録は読むだけで、タグや記録の文面は決して口にしない。会話はこの続きから。\n<conversation>\n" + "\n".join(lines) + "\n</conversation>")


def history(turns: list[dict], named: bool = False) -> list[dict]:
    """The conversation for a new stream: its last turns, the user's first, each side in turn. ``named``: who said each of the users'."""
    def text(turn: dict) -> str:
        said = turn["text"].strip()[:4000]
        return f"{turn['name']}：{said}" if named and turn["role"] == "user" and turn.get("name") else said

    history = [{"role": turn["role"], "text": text(turn), **({"asked": turn["asked"]} if turn.get("asked") else {})}
               for turn in turns[-REMEMBERED:] if turn["text"].strip()]
    while history and history[0]["role"] != "user":
        history = history[1:]
    return history
