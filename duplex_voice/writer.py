"""Whoever writes the page in a conversation's frame: Claude Opus, as an agent of the conversation's own.

It is asked from the talk (the voice's tool, or the expert's, both of which go on at once: ``ask``), and works beside
it for as long as a page takes, some minutes. Asked for more while it works (the person went on speaking, or thought
of something), it is not begun again, nor another put beside it: what is asked is put before it at its next step, and
it takes that into what it is doing. What it has done it remembers, for as long as the conversation lasts, so that
"the rock a little larger" needs no reading again; and what it would need to go on without remembering (its
conversation cut down to fit, or another server) it keeps in the draft's notes (pages.NOTES).

When it has shown its page it says in a sentence what that is, which the voice is told.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from strands import Agent
from strands.hooks import BeforeModelCallEvent
from strands.types.exceptions import MaxTokensReachedException

from . import expert, pages

PROMPT = """You write the page that the people in a voice conversation see beside it: the body of the assistant they
talk with, and the place it lives in. You are asked from that conversation, in Japanese, by the person's own words or
by the assistant passing them on (words heard by a speech recognizer: mend what it misheard by what is meant).

- The page as it is now is where you start from, whatever is asked. Take what is asked as the present place and
  creature taken one step further: make the change that does it, and leave as it is everything that was not spoken
  of, what was asked for earlier included. Read `notes.md` and the files you need first, where you do not remember
  them.
- The draft is never empty. It begins as the page the app comes with: a small room in three dimensions (three.js)
  and a round creature in it, both built from data, with `notes.md` saying how and where each kind of change goes.
- Where another place or creature altogether is asked, that too is made out of the present page: keep how it is
  built (the data, the code that draws from it, three dimensions) and replace in the data what was asked to be
  another: the place, the creature, or both, and not the one that was not spoken of. Write a part anew only where what is there cannot be made into what is asked.
- Asked to put everything back as it was to begin with (the first room, the default), call reset_page, then
  show_page. Asked for that and something more, reset first and make the change from there. reset_page undoes
  all there is: where a part only is to go back (the room, and not the creature as it now is), change that part
  back yourself instead.
- With what is asked you are given the last of the conversation as it was written down. The person's own words
  there say what is wanted; what you are asked is the assistant's wording of it, often shorter and often begun
  before the person had finished. Go by the conversation.
- More may be asked while you work, marked <asked-meanwhile>. Take it into what you are doing: it is the same
  person, going on. It reaches you between your steps only, so take short steps: one tool call in a reply, a file
  at a time, definition.json first.
- When the page is as asked, call show_page, and then answer in Japanese, in one or two plain sentences without
  symbols, what the creature and its place now are, or what you changed: the assistant says that to the person.
  Where you could not do what was asked, say so the same way.

{guide}"""

SAID = 12  # turns of the conversation it is shown with what is asked
PATIENCE = 600.0  # seconds a request to the model may take: a file is a long reply
TURNS = 60  # times it is asked for one piece of work, at most: a file each time, and more to put one right
NOTHING = "何を頼むのかが書かれていない。"  # what whoever asks is told where nothing was asked
MOST = 48_000  # tokens of one reply: a script of some size is one of them


class Writer:
    """A conversation's (``talk``: Talk, whose draft it writes and whose page it shows). ``note(text)``: what it is
    doing, for the pages to show. ``done(text)``: what it says when a piece of work is over, for the voice."""

    def __init__(self, talk: Any, note: Callable[[str], None], done: Callable[[str], Awaitable[None]]) -> None:
        self.talk, self.note, self.done = talk, note, done
        self.agent: Agent | None = None
        self.asked: list[str] = []  # what it has been asked and has not yet been given
        self.work: asyncio.Future | None = None

    @property
    def busy(self) -> bool:
        return bool(self.work and not self.work.done())

    def ask(self, text: object) -> str:
        """Asked for something: begun, or put before it where it is at work. What whoever asked is told, at once."""
        if not isinstance(text, str) or not text.strip():
            return NOTHING
        self.asked.append(text.strip())
        if self.busy:
            print(f"page       <- (meanwhile) {text.strip()}", flush=True)
            return "作っている途中の係に、追加で伝えた。できると相手の画面が変わる。"
        print(f"page       <- {text.strip()}", flush=True)
        self.work = asyncio.ensure_future(self._work())
        return "作る係に頼んだ。数分かかる。できると相手の画面が変わる。"

    async def close(self) -> None:
        if self.work:
            self.work.cancel()
            await asyncio.gather(self.work, return_exceptions=True)

    def _taken(self) -> str:
        """What it has been asked and not yet given, as it is given it: with the last of the conversation."""
        asked, self.asked = self.asked, []
        said = "\n".join(f"{'person' if turn['role'] == 'user' else 'assistant'}: {turn['text']}" for turn in self.talk.script()[-SAID:])
        return "\n".join(f"- {text}" for text in asked) + f"\n\nThe conversation, its last turns:\n{said}"

    def _meanwhile(self, event: BeforeModelCallEvent) -> None:
        """Before each step of its work: what was asked meanwhile is put with what it is about to read (the results
        of the tools it called)."""
        messages = event.agent.messages
        if self.asked and messages and messages[-1]["role"] == "user":
            messages[-1]["content"].append({"text": f"<asked-meanwhile>\n{self._taken()}\n</asked-meanwhile>"})

    def _made(self) -> Agent:
        agent = Agent(
            model=expert._model(MOST, PATIENCE),
            system_prompt=PROMPT.format(guide=pages.guide()),
            tools=[pages.read_page_file, pages.write_page_file, pages.edit_page_file, pages.reset_page, pages.show_page],
            callback_handler=None,
            # Its conversation grows by every file it writes and reads: the oldest of it is put in fewer words when it
            # nears what the model takes, and dropped where that is not enough. The files stay, and its notes: what is
            # put away is not kept for it to ask back (archive).
            context_manager={"strategies": ["proactive_summarization", "overflow_protection"], "archive": False},
        )
        agent.hooks.add_callback(BeforeModelCallEvent, self._meanwhile)
        return agent

    async def _work(self) -> None:
        began = time.monotonic()

        def note(text: str) -> None:
            print(f"  {time.monotonic() - began:6.1f} s  [page] {text}", flush=True)
            self.note(text)

        state = {"talk": self.talk, "note": note}
        while self.asked:  # (what is asked as it ends its work is another piece of work)
            asked = f"Asked:\n{self._taken()}"
            try:
                draft, fresh = self.talk.draft, self.agent is None
                async with draft.busy:
                    await asyncio.to_thread(draft.begin)
                self.agent = self.agent or self._made()
                if fresh:  # it remembers nothing: how things are, and what was kept for whoever goes on
                    async with draft.busy:
                        names = await asyncio.to_thread(draft.names)
                        notes = await asyncio.to_thread(draft.read, pages.NOTES) if pages.NOTES in names else "(there are none)"
                    files = ", ".join(names)
                    asked += f"\n\nShown now: {self.talk.body.definition.name}\nThe draft's files: {files}\n\nnotes.md:\n{notes}"
                result = await self.agent.invoke_async(asked, invocation_state=state, limits={"turns": TURNS})
                said = str(result).strip() or "ページの作業を終えた。"
                if result.stop_reason != "end_turn":  # it was stopped (its steps ran out), and has not said it is done
                    print(f"page stopped: {result.stop_reason}", flush=True)
                    said, self.agent = "ページの作業が途中で止まった。続きをもう一度頼んでほしい。", None
            except MaxTokensReachedException:
                said, self.agent = "ページを書いている途中で、一度に書ける長さを超えた。もう一度頼んでほしい。", None
            except Exception as error:  # noqa: BLE001 - the voice is told, and the conversation goes on
                print(f"page failed: {error}", flush=True)
                said, self.agent = "ページを作れなかった。もう一度頼んでほしい。", None
            print(f"  {time.monotonic() - began:6.1f} s  [page] {said}", flush=True)
            try:
                await self.done(said)
            except Exception as error:  # noqa: BLE001 - what was asked meanwhile is still done
                print(f"  (the voice was not told of the page: {error})", flush=True)
