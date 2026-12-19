"""The notes kept of older turns: when they are written again, from what, and what happens when they cannot be."""

import asyncio
from types import SimpleNamespace

import pytest

from duplex_voice import llm
from duplex_voice import memory as memory_module
from duplex_voice.memory import Memory
from duplex_voice.transcript import Transcript, spoken


class Haiku:
    """Stands in for the fast model: answers each request with the next of ``replies`` (a text, or an error to raise)."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.asked: list[dict] = []
        self.messages = SimpleNamespace(create=self.create)

    async def create(self, **request):
        self.asked.append(request)
        await asyncio.sleep(0)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        text, stop = reply if isinstance(reply, tuple) else (reply, "end_turn")
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop, usage=SimpleNamespace(output_tokens=len(text)))


@pytest.fixture
def haiku(monkeypatch):
    def use(*replies) -> Haiku:
        fake = Haiku(*replies)
        monkeypatch.setattr(llm, "client", lambda: fake)
        return fake

    return use


def talk(turns: int) -> Transcript:
    log = Transcript(lambda who: 0.0, [])
    for n in range(turns):
        log.history.append(
            {"role": "assistant", "text": f"返事{n}"}
            if n % 2
            else {"role": "user", "text": f"発言{n}", "sonic": f"発言{n}", "heard": "", "close": 0.0, "id": n + 1, "name": "A"}
        )
    return log


def make(log: Transcript, over: int = 6, keep: int = 3, many: bool = False) -> tuple[Memory, list]:
    told: list = []

    def script() -> list[dict]:  # as Talk shows the turns: what was said and, under it, what else happened before the next
        between = log.between()
        return [{"role": turn["role"], "text": spoken(turn, many) + "".join(f"\nevent: {entry}" for entry in between.get(id(turn), []))} for turn in log.turns]

    return Memory(log, script, lambda *said, **more: told.append((said, more)), over, keep), told


def test_the_notes_are_written_once_enough_turns_have_gathered(haiku):
    async def run():
        fake = haiku("覚え書き")
        log = talk(6)
        memory, told = make(log)
        memory.grown()
        assert memory._task is None  # six, and more than six are wanted
        log.history.append({"role": "user", "text": "発言6", "sonic": "発言6", "heard": "", "close": 0.0, "id": 7})
        memory.grown()
        memory.grown()  # while one is being written, no other is begun
        assert memory._task is not None
        await memory._task
        assert len(fake.asked) == 1
        assert (memory.text, memory.upto) == ("覚え書き", 4)  # all but the last three
        asked = fake.asked[0]["messages"][0]["content"]
        assert "相手: 発言0" in asked and "話し手: 返事3" in asked and "発言4" not in asked and "これまでの覚え書き" not in asked
        assert told[0] == (("Haiku is summarizing the older turns", "digest"), {}) and told[-1][1] == {"done": True}

    asyncio.run(run())


def test_the_next_notes_go_on_from_the_last(haiku):
    async def run():
        fake = haiku("一回目", "二回目")
        log = talk(7)
        memory, _ = make(log)
        await memory.digest()
        log.history.extend(talk(8).turns[:6])
        log.history.append("the creature headed to the kitchen to make tea")  # after the last turn, which is said back to the one before
        log.history.extend(talk(4).turns[:3])
        await memory.digest()
        # All but the last three, and on to the next turn of a user's: a new stream is told the rest from one, so
        # what was said back to the turn before, and what happened then, has to be in the notes.
        assert (memory.text, memory.upto) == ("二回目", 13) and log.between()[id(log.turns[12])] and log.turns[13]["role"] == "user"
        asked = fake.asked[1]["messages"][0]["content"]
        assert asked.startswith("これまでの覚え書き:\n一回目\n\n書き起こし:\n") and asked.count("発言0") == 1  # only the turns since
        assert asked.endswith("話し手: 返事5\nevent: the creature headed to the kitchen to make tea")

    asyncio.run(run())


@pytest.mark.parametrize("reply", [RuntimeError("no"), ("", "end_turn"), ("途中まで", "max_tokens")])
def test_notes_that_could_not_be_written_are_not_tried_again_at_once(haiku, reply):
    async def run():
        fake = haiku(reply, "次は書けた")
        log = talk(7)
        memory, told = make(log)
        await memory.digest()
        assert (memory.text, memory.upto) == ("", 0)
        assert told[-1] == (("Could not summarize (the turns stay as they are)", "digest"), {"done": True})
        memory.grown()
        assert memory._task is None and len(fake.asked) == 1  # not at every turn
        log.history.extend(talk(memory_module.RETRY).turns)
        memory.grown()
        assert memory._task is not None
        await memory._task
        assert memory.text == "次は書けた"

    asyncio.run(run())


def test_those_who_come_in_together_are_given_one_summary(haiku):
    async def run():
        fake = haiku("ここまでの話")
        memory, _ = make(talk(12), many=True)
        first, second = await asyncio.gather(memory.recalled(8), memory.recalled(8))
        assert first == second == "ここまでの話" and len(fake.asked) == 1
        assert await memory.recalled(8) == "ここまでの話" and len(fake.asked) == 1  # and whoever comes next, while it still holds
        asked = fake.asked[0]
        assert asked["system"] == memory_module.RECAP and "話した人: A：発言0" in asked["messages"][0]["content"]

    asyncio.run(run())


def test_a_summary_for_people_never_reaches_past_what_was_asked(haiku):
    """The page is shown the turns after ``upto`` word for word: a summary that went further would tell it those twice."""

    async def run():
        fake = haiku("覚え書き", "8 まで", "6 まで")
        log = talk(12)
        memory, _ = make(log)
        await memory.digest()  # the notes: of the first ten (all but the last three, and what was said back to the ninth)
        assert memory.upto == 10
        assert await memory.recalled(8) == "8 まで"
        content = fake.asked[1]["messages"][0]["content"]
        assert "覚え書き" not in content and "発言0" in content and "発言8" not in content  # from the beginning, not from the notes
        assert await memory.recalled(6) == "6 まで"  # nor from the one of eight
        assert "8 まで" not in fake.asked[2]["messages"][0]["content"] and "発言6" not in fake.asked[2]["messages"][0]["content"]

    asyncio.run(run())


def test_a_summary_for_people_goes_on_from_whichever_reaches_further(haiku):
    async def run():
        fake = haiku("覚え書き", "人向け", "人向け 2")
        log = talk(12)
        memory, _ = make(log)
        await memory.digest()  # the notes: of the first nine
        assert await memory.recalled(10) == "人向け"
        assert fake.asked[1]["messages"][0]["content"].startswith("これまでの覚え書き:\n覚え書き\n\n")  # from the notes
        log.history.extend(talk(4).turns)
        assert await memory.recalled(14) == "人向け 2"
        assert fake.asked[2]["messages"][0]["content"].startswith("ここまでの話:\n人向け\n\n")  # from its own last

    asyncio.run(run())


def test_a_page_goes_without_a_summary_that_could_not_be_made(haiku):
    async def run():
        haiku(RuntimeError("no"), "今度は")
        memory, _ = make(talk(12))
        assert await memory.recalled(8) == ""
        assert await memory.recalled(8) == "今度は"  # and the next one to come in has it tried again

    asyncio.run(run())
