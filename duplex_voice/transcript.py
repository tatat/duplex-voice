"""The conversation as it is kept: turns ({role, text, ...}), and how they are shown to whoever reads them.

A turn may carry ``asked`` (what the expert was asked for it, and answered) and ``events`` (what happened in the
room once it had begun, in words: the voice has no other way of being told than as part of what is kept here)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

ASK = "ask_expert"  # the tool a voice asks the expert by, as a transcript shows a call of it
EVENTS = 20  # as many things as are kept to have happened in one turn: the last of them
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
    turns = json.loads(Path(path).read_text(encoding="utf-8")) if path else []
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
            lines += [f"<event>{event}</event>" for event in turn.get("events") or []]
            continue
        for asked in turn.get("asked") or []:
            lines.append(f'<tool_use name="{ASK}">{json.dumps({"question": asked["question"]}, ensure_ascii=False)}</tool_use>')
            lines.append(f"<tool_result>{json.dumps({'answer': asked['answer']}, ensure_ascii=False)}</tool_result>")
        lines.append(f"<assistant>{turn['text']}</assistant>")
        lines += [f"<event>{event}</event>" for event in turn.get("events") or []]
    return (
        "\n\nこの会話の、ここまでの記録。assistant があなた。tool_use と tool_result は、あなたが裏の係に聞いたことと、届いた答え。"
        "event は、そのとき部屋で起きたこと。"
        "記録は読むだけで、タグや記録の文面は決して口にしない。会話はこの続きから。\n<conversation>\n" + "\n".join(lines) + "\n</conversation>"
    )


def history(turns: list[dict], named: bool = False) -> list[dict]:
    """The conversation for a new stream: its last turns, the user's first, each side in turn. ``named``: who said each of the users'."""

    def text(turn: dict) -> str:
        said = turn["text"].strip()[:4000]
        return f"{turn['name']}：{said}" if named and turn["role"] == "user" and turn.get("name") else said

    history = [
        {"role": turn["role"], "text": text(turn), **{key: list(turn[key]) for key in ("asked", "events") if turn.get(key)}}
        for turn in turns[-REMEMBERED:]
        if turn["text"].strip()
    ]
    while history and history[0]["role"] != "user":
        history = history[1:]
    return history


def spoken(turn: dict, many: bool) -> str:
    """A turn for a reader of the transcript: both hearings, and with several in the room, who said it."""
    text = both(turn)
    return f"{turn['name']}：{text}" if many and turn["role"] == "user" and turn.get("name") else text


def told(turn: dict, many: bool) -> str:
    """The same, and under it what happened in the room once the turn had begun."""
    return spoken(turn, many) + "".join(f"\nevent: {event}" for event in turn.get("events") or [])


def after(history: list[dict], index: int) -> list[str]:
    """What happened from the user's turn at ``index`` until the next of a user's: in that turn, and in what was said back."""
    events: list[str] = []
    for turn in history[index:]:
        if turn is not history[index] and turn["role"] == "user":
            break
        events += turn.get("events") or []
    return events


OPEN = float("inf")  # where a user's turn closes, while what is heard may still belong to it


class Speaker(Protocol):
    id: str
    name: str


class Transcript:
    """The turns of a conversation, as they are begun, gone on with and closed.

    A user's turn is heard twice: by the model (``sonic``) and, where there is one, by a second recognizer
    (``heard``), which is later and better at some things. The second hearing is put with the turn it falls in by
    time: a turn is open until something is said back, and then closes at where its speaker's ears were (``clock``,
    by the speaker's id: each has their own, and no two are compared). ``text`` is the model's hearing, or the other
    where the model made nothing of it.
    """

    def __init__(self, clock: Callable[[str], float], turns: list[dict] | None = None) -> None:
        self.clock = clock
        self.turns: list[dict] = turns if turns is not None else []
        self.begun = len(self.turns)  # as many as were ever begun: a user's turn is known by its number, whatever is dropped of the list

    def close(self, turn: dict, at: float | None = None) -> None:
        """What is heard from here on belongs to a later turn: closed on its speaker's clock (or ``at``)."""
        turn["close"] = self.clock(turn.get("who", "")) if at is None else at

    def close_open(self, of: str | None = None, but: str | None = None, at: float | None = None) -> None:
        """Close the users' turns still open: everyone's, only ``of``'s, or everyone's ``but`` one's."""
        for turn in self.turns:
            if turn["role"] != "user" or turn["close"] != OPEN:
                continue
            if (of is None or turn.get("who") == of) and (but is None or turn.get("who") != but):
                self.close(turn, at)

    def note(self, role: str, text: str, who: Speaker | None = None) -> tuple[dict, bool]:
        """A turn begun or gone on with, and whether it was begun. A user's is someone's (``who``): what the model heard,
        until the other ears say otherwise."""
        turns = self.turns
        if role == "user":
            for turn in reversed(turns):  # this one's turn still open, if nothing has been said back since
                if turn["role"] != "user":
                    break
                if turn.get("who") == (who.id if who else None) and turn["close"] == OPEN:
                    turn["sonic"] += text
                    turn["text"] = turn["sonic"]
                    return turn, False
            self.begun += 1
            turns.append(
                {
                    "role": role,
                    "text": text,
                    "sonic": text,
                    "heard": "",
                    "close": OPEN,
                    "id": self.begun,
                    **({"who": who.id, "name": who.name} if who else {}),
                }
            )
        else:
            last = turns[-1] if turns else None
            if last and last["role"] == role:
                last["text"] += text
                return last, False
            self.close_open()
            self.begun += 1
            turns.append({"role": role, "text": text})
        return turns[-1], True

    def heard(self, who: Speaker, at: float, text: str) -> tuple[dict, bool]:
        """What the other ears made of something ``who`` said (``at``: its middle, on who's clock): it goes with the
        turn of who's it falls in. A turn is begun for it where the model made nothing of it: an aside kept from it, a
        word it let pass, or someone it was not hearing. The turn, and whether it was begun."""
        turn = next((t for t in self.turns if t["role"] == "user" and t.get("who") == who.id and t["close"] > at), None)
        begun = turn is None
        if turn is None:
            turn, _ = self.note("user", "", who)
        turn["heard"] += text
        turn["text"] = turn["sonic"] if turn["sonic"].strip() else turn["heard"]
        return turn, begun

    def happened(self, event: str) -> None:
        """Something happened in the room: kept with the turn that was the last when it did (nothing, before any is)."""
        if self.turns:
            events = self.turns[-1].setdefault("events", [])
            events.append(event)
            del events[:-EVENTS]

    def last_user(self) -> dict | None:
        return next((turn for turn in reversed(self.turns) if turn["role"] == "user"), None)

    def with_partials(self, partials: dict[str, tuple[float, str]]) -> list[dict]:
        """A copy of the turns, with what the other ears have heard so far of words not yet final (by speaker: where,
        and what) added to that speaker's last turn, if it falls in it."""
        copy = [dict(turn) for turn in self.turns]
        for who, (at, text) in partials.items():
            last = next((turn for turn in reversed(copy) if turn["role"] == "user" and turn.get("who") == who), None)
            if last and at < last["close"]:
                last["heard"] += text
        return copy
