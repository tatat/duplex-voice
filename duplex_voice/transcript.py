"""The conversation as it is kept: all that happens in it, in the order it does (``history``), and how the turns of
it ({role, text, ...}) are shown to whoever reads them.

What is said is kept as turns; what else happens (to the creature in the room: character.py) is kept between them,
as itself, by whoever it happens to. A turn may carry ``asked`` (what the expert was asked for it, and answered)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

ASK = "ask_expert"  # the tool a voice asks the expert by, as a transcript shows a call of it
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


def history(turns: list[dict], events: dict[int | None, list[str]], before: list[str], named: bool = False) -> list[dict]:
    """The conversation for a new stream: the last of ``turns``, the user's first, each side in turn. ``named``: who
    said each of the users'. ``events``: what else happened once a turn had begun, in words, by the turn (its id()).
    Of a turn the stream is not told, what happened is told with the one before it, or, there being none, before
    the first (``before``), after what happened before ``turns`` that nothing else tells of (given as ``before``)."""
    told: list[dict] = []
    early = list(before)
    for index, turn in enumerate(turns):
        happened = list(events.get(id(turn), []))
        said = turn["text"].strip()[:4000]
        if index >= len(turns) - REMEMBERED and said and (told or turn["role"] == "user"):
            told.append(
                {
                    "role": turn["role"],
                    "text": f"{turn['name']}：{said}" if named and turn["role"] == "user" and turn.get("name") else said,
                    **({"asked": list(turn["asked"])} if turn.get("asked") else {}),
                    **({"built": True} if turn.get("built") else {}),
                    **({"events": happened} if happened else {}),
                }
            )
        elif told and happened:
            told[-1].setdefault("events", []).extend(happened)
        else:
            early += happened
    if early and told:
        told[0]["before"] = early
    return told


def spoken(turn: dict, many: bool) -> str:
    """A turn for a reader of the transcript: both hearings (or that it was written, not heard), and with several in
    the room, who said it."""
    text = both(turn) + (TYPED if turn.get("typed") else "")
    return f"{turn['name']}：{text}" if many and turn["role"] == "user" and turn.get("name") else text


def after(history: list[dict], index: int) -> list[str]:
    """What happened from the user's turn at ``index`` (of what a new stream is told: ``history``) until the next of
    a user's: in that turn, and in what was said back."""
    events: list[str] = []
    for turn in history[index:]:
        if turn is not history[index] and turn["role"] == "user":
            break
        events += turn.get("events") or []
    return events


TYPED = "（文字で入力）"  # after a turn that its speaker wrote, for a reader of the transcript
OPEN = float("inf")  # where a user's turn closes, while what is heard may still belong to it


class Speaker(Protocol):
    id: str
    name: str


class Transcript:
    """The turns of a conversation, as they are begun, gone on with and closed: kept in ``history``, each where it
    began among whatever else happens in the conversation (which others put there: a turn is what is a dict).

    A user's turn is heard twice: by the model (``sonic``) and, where there is one, by a second recognizer
    (``heard``), which is later and better at some things. The second hearing is put with the turn it falls in by
    time: a turn is open until something is said back, and then closes at where its speaker's ears were (``clock``,
    by the speaker's id: each has their own, and no two are compared). ``text`` is the model's hearing, or the other
    where the model made nothing of it.
    """

    def __init__(self, clock: Callable[[str], float], history: list[Any], turns: list[dict] | None = None) -> None:
        self.clock = clock
        self.history = history
        self.history.extend(turns or [])  # (a conversation to begin from)
        self.begun = len(self.turns)  # as many as were ever begun: a user's turn is known by its number, whatever is dropped of the list

    @property
    def turns(self) -> list[dict]:
        return [entry for entry in self.history if isinstance(entry, dict)]

    def between(self) -> dict[int | None, list[Any]]:
        """What else happened once each turn had begun and before the next did, by the turn (its id()); and, by None,
        what happened before anything was said."""
        found: dict[int | None, list[Any]] = {}
        turn: dict | None = None
        for entry in self.history:
            if isinstance(entry, dict):
                turn = entry
            else:
                found.setdefault(id(turn) if turn is not None else None, []).append(entry)
        return found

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
            turn = {
                "role": role,
                "text": text,
                "sonic": text,
                "heard": "",
                "close": OPEN,
                "id": self.begun,
                **({"who": who.id, "name": who.name} if who else {}),
            }
        else:
            last = turns[-1] if turns else None
            # Something written or attached since (an entry that ``breaks``) is between what was said before it and
            # what is said now: those are two turns, in the order it all happened.
            broken = False
            for entry in reversed(self.history):
                if entry is last:
                    break
                broken = broken or getattr(entry, "breaks", False)
            if last and last["role"] == role and not broken:
                last["text"] += text
                return last, False
            self.close_open()
            self.begun += 1
            turn = {"role": role, "text": text}
        self.history.append(turn)
        return turn, True

    def typed(self, text: str, who: Speaker) -> dict:
        """A turn ``who`` wrote: whole as it is, and closed from the first, so that nothing heard is put with it."""
        self.close_open(of=who.id)
        turn, _ = self.note("user", text, who)
        turn["typed"], turn["close"] = True, 0.0
        return turn

    def heard(self, who: Speaker, at: float, text: str) -> tuple[dict, bool]:
        """What the other ears made of something ``who`` said (``at``: its middle, on who's clock): it goes with the
        turn of who's it falls in. A turn is begun for it where the model made nothing of it: a
        word it let pass, or someone it was not hearing. The turn, and whether it was begun."""
        turn = next((t for t in self.turns if t["role"] == "user" and t.get("who") == who.id and t["close"] > at), None)
        begun = turn is None
        if turn is None:
            turn, _ = self.note("user", "", who)
        turn["heard"] += text
        turn["text"] = turn["sonic"] if turn["sonic"].strip() else turn["heard"]
        return turn, begun

    def last_user(self) -> dict | None:
        """The last thing a user said, but for what was written in a meeting and not to the voice (``apart``)."""
        return next((turn for turn in reversed(self.turns) if turn["role"] == "user" and not turn.get("apart")), None)

    def with_partials(self, partials: dict[str, tuple[float, str]]) -> list[dict]:
        """A copy of the turns, with what the other ears have heard so far of words not yet final (by speaker: where,
        and what) added to that speaker's last turn, if it falls in it."""
        copy = [dict(turn) for turn in self.turns]
        for who, (at, text) in partials.items():
            last = next((turn for turn in reversed(copy) if turn["role"] == "user" and turn.get("who") == who), None)
            if last and at < last["close"]:
                last["heard"] += text
        return copy
