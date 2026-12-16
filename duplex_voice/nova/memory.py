"""What is kept of a long conversation in fewer words: the fast model's summaries of its older turns."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from .. import llm
from . import prompts
from .transcript import Transcript, told

RETRY = 6  # turns after a summary that could not be made before another is tried


class Memory:
    """Two summaries of the turns so far, each going on from where it last reached.

    The model's own notes (``text``, of ``turns[:upto]``): a new stream is told them, and only the turns after them
    word for word. They are written again whenever more than ``over`` turns have gathered since, all but the last
    ``keep``. And a summary for people (``recalled``), for a page coming into a room where the talk has been going on.
    """

    def __init__(self, log: Transcript, many: Callable[[], bool], tell: Callable[..., None], over: int, keep: int) -> None:
        self.log, self.many, self.tell, self.over, self.keep = log, many, tell, over, keep
        self.memo: dict = {"text": "", "upto": 0}
        # What a page coming in is told: it goes on from the last one made, or from the notes where they reach further.
        self.recap: dict = {"text": "", "upto": 0, "readers": True}
        self._making: tuple[int, asyncio.Future] | None = None
        self._busy = False
        self._after = 0  # no new try at the notes before there are this many turns
        self._task: asyncio.Future | None = None

    @property
    def text(self) -> str:
        return self.memo["text"]

    @property
    def upto(self) -> int:
        return self.memo["upto"]

    def pending(self) -> list[asyncio.Future]:
        """What is being written now, for whoever ends the conversation to stop."""
        return [task for task in (self._task, self._making[1] if self._making else None) if task and not task.done()]

    def grown(self) -> None:
        """A turn has been begun: the notes are written again if enough have gathered."""
        turns = self.log.turns
        if len(turns) - self.upto > self.over and not self._busy and len(turns) >= self._after:
            self._busy = True
            self._task = asyncio.ensure_future(self.digest())  # kept: a task nobody holds may be thrown away before it is done

    async def summarize(self, base: dict, upto: int, readers: bool = False) -> str:
        """Haiku's summary of turns[:upto], from ``base`` (one of turns[:base["upto"]]) and the turns after it; empty if it wrote none.

        For the model to go on from (the notes), or, with ``readers``, for people coming into the room.
        """
        user, voice = ("話した人", "声の主") if readers else ("相手", "話し手")
        many = self.many()
        script = "\n".join(f"{user if t['role'] == 'user' else voice}: {told(t, many)}" for t in self.log.turns[base["upto"] : upto])
        known = ("ここまでの話" if base.get("readers") else "これまでの覚え書き") if base["text"] else ""
        reply = await llm.client().messages.create(
            model=llm.FAST,
            max_tokens=4000,
            system=prompts.RECAP if readers else prompts.SUMMARY,
            messages=[{"role": "user", "content": (f"{known}:\n{base['text']}\n\n" if known else "") + f"書き起こし:\n{script}"}],
            # Left to think, it now and then thinks the tokens it may write away over something odd in the talk, and writes nothing.
            thinking={"type": "disabled"},
        )
        text = "".join(block.text for block in reply.content if block.type == "text").strip()
        if reply.stop_reason != "end_turn" or not text:
            print(
                f"  (Haiku's summary not kept: it stopped on {reply.stop_reason} after {reply.usage.output_tokens} tokens, "
                f"with {len(text)} characters written, in {[block.type for block in reply.content]})",
                flush=True,
            )
            return ""
        return text

    async def recalled(self, upto: int) -> str:
        """A summary of turns[:upto] for people, made once however many come in meanwhile; empty if none could be made."""
        recap = self.recap
        if recap["upto"] == upto and recap["text"]:
            return recap["text"]
        if self._making is None or self._making[0] != upto:
            # From the summary that reaches furthest without going past ``upto``: the page is shown the turns after
            # ``upto`` word for word, and one that went further would tell it those twice.
            within = [one for one in (recap, self.memo) if one["text"] and one["upto"] <= upto]
            base = max(within, key=lambda one: one["upto"]) if within else {"text": "", "upto": 0}
            self._making = (upto, asyncio.ensure_future(self.summarize(dict(base), upto, readers=True)))
        making = self._making[1]
        try:
            text = await asyncio.shield(making)
        except Exception as error:  # noqa: BLE001 - the page goes without
            print(f"  (no summary for a page coming in: {error})", flush=True)
            text = ""
        finally:
            if self._making and self._making[1] is making:
                self._making = None
        if text and upto > recap["upto"]:
            recap["text"], recap["upto"] = text, upto
            print(f"  [haiku] summary of the first {upto} turns, for a page coming in: {text}", flush=True)
        return text

    async def digest(self) -> None:
        """Haiku writes down what the older turns said, so that a new stream need not be told them word for word."""
        memo, tell = self.memo, self.tell
        turns = self.log.turns
        upto = len(turns) - self.keep
        while upto < len(turns) and turns[upto]["role"] != "user":
            upto += 1  # up to a turn of a user's: a new stream is told the rest from one (history), and nothing of what came before it
        tell("Haiku が古い会話を要約している", "digest")
        try:
            text = await self.summarize(memo, upto)
            if text:
                memo["text"], memo["upto"] = text, upto
                print(f"  [haiku] summary of the first {upto} turns: {text}", flush=True)
                tell(f"Haiku が最初の {upto} 発言を要約した", "digest", done=True)
        except BaseException as error:
            print(f"  (not summarized: {type(error).__name__}: {error})", flush=True)
            if not isinstance(error, Exception):
                raise
        finally:
            if memo["upto"] != upto:
                self._after = len(self.log.turns) + RETRY  # not again at every turn
                tell("要約できなかった（発言はそのまま残る）", "digest", done=True)
            self._busy = False
