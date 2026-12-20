"""The expert: its answer in two parts, a search in between, and what is said when it cannot answer."""

import asyncio
import json
from typing import Any

import pytest
from strands.models import Model

from duplex_voice import expert, websearch

TURNS = [{"role": "user", "text": "富士山の高さは"}, {"role": "assistant", "text": "えっと"}, {"role": "user", "text": ""}]


class Reply:
    """One answer of the model's: ``deltas`` of text, then the tools it calls (``calls``: ``(id, input)``, the web search; or ``(id, input, name)``), and why it stopped."""

    def __init__(self, deltas, stop="end_turn", content=()):
        self.deltas, self.stop, self.calls = deltas, stop, list(content)


class Opus(Model):
    """Stands in for the model that thinks, as the agent sees a model: answers each request with the next of ``replies``."""

    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []

    def update_config(self, **config: Any) -> None:
        pass

    def get_config(self) -> dict:
        return {"model_id": "opus"}

    async def structured_output(self, *args: Any, **kwargs: Any):
        raise NotImplementedError
        yield

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs: Any):
        self.asked.append(
            {
                "messages": json.loads(json.dumps(messages, default=lambda data: f"<{len(data)} bytes>")),
                "tools": [spec["name"] for spec in tool_specs or []],
                "system": system_prompt,
            }
        )
        reply = self.replies.pop(0)
        yield {"messageStart": {"role": "assistant"}}
        if reply.deltas:
            yield {"contentBlockStart": {"start": {}}}
            for delta in reply.deltas:
                if isinstance(delta, Exception):
                    raise delta
                yield {"contentBlockDelta": {"delta": {"text": delta}}}
            yield {"contentBlockStop": {}}
        for use, given, *named in reply.calls:
            yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": use, "name": named[0] if named else "web_search"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(given)}}}}
            yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": reply.stop}}
        yield {"metadata": {"usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2}, "metrics": {"latencyMs": 1}}}


@pytest.fixture
def opus(monkeypatch):
    def use(*replies) -> Opus:
        fake = Opus(*replies)
        monkeypatch.setattr(expert, "_model", lambda: fake)
        return fake

    return use


def results(request: dict) -> list[dict]:
    """What the tools answered, as the model is told in the last message of ``request``."""
    return [block["toolResult"] for block in request["messages"][-1]["content"]]


def parts(turns=TURNS, question="", tell=None) -> list[str]:
    async def all_of_it():
        return [part async for part in expert.think(turns, question, tell=tell)]

    return asyncio.run(all_of_it())


def test_the_first_sentence_comes_alone_and_the_rest_in_one_piece(opus):
    fake = opus(Reply(["3776メー", "トルです。日本で", "いちばん高い。", "山梨と静岡にある。"]))
    assert parts() == ["3776メートルです。", "日本でいちばん高い。山梨と静岡にある。"]
    asked = fake.asked[0]["messages"][0]["content"][0]["text"]
    assert "相手: 富士山の高さは\n話す係: えっと" in asked  # a turn without words is left out
    assert "話す係からの質問" not in asked


def test_an_answer_of_one_sentence_is_one_part(opus):
    opus(Reply(["3776メートルです。"]))
    assert parts() == ["3776メートルです。"]


def test_the_question_the_voice_asked_goes_with_the_transcript(opus):
    fake = opus(Reply(["はい。"]))
    parts(question="富士山の高さは？")
    assert fake.asked[0]["messages"][0]["content"][0]["text"].endswith("話す係からの質問: 富士山の高さは？")
    assert fake.asked[0]["tools"] == []  # no web search unless it was set up


def test_it_searches_and_then_answers(opus, monkeypatch):
    found = []

    async def search(query: str) -> str:
        found.append(query)
        return "結果: 3776 m"

    monkeypatch.setattr(websearch, "enabled", lambda: True)
    monkeypatch.setattr(websearch, "search", search)
    call = ("t1", {"query": "富士山 標高"})
    fake = opus(Reply([], stop="tool_use", content=[call]), Reply(["3776メートルです。"]))
    told: list[str] = []
    assert parts(tell=told.append) == ["3776メートルです。"]
    assert found == ["富士山 標高"] and told == ["Web を検索: 富士山 標高"]
    assert fake.asked[0]["tools"] == ["web_search"]
    assert [(r["toolUseId"], r["status"], r["content"]) for r in results(fake.asked[1])] == [("t1", "success", [{"text": "結果: 3776 m"}])]


def test_when_it_cannot_be_asked_the_voice_still_has_something_to_say(opus):
    opus(Reply([RuntimeError("no connection")]))
    told: list[str] = []
    assert parts(tell=told.append) == ["いま調べられなかった。"]
    assert told == ["Opus could not be asked: no connection"]


def test_cut_off_after_its_first_sentence_it_says_no_more(opus):
    opus(Reply(["3776メートルです。", "日本で", RuntimeError("cut")]))
    assert parts() == ["3776メートルです。"]


def test_a_refusal_is_said_as_one(opus):
    opus(Reply([], stop="refusal"))
    assert parts() == ["その内容には答えられない。"]


@pytest.fixture
def searching(monkeypatch):
    found: list[str] = []

    async def search(query: str) -> str:
        found.append(query)
        return f"結果: {query}"

    monkeypatch.setattr(websearch, "enabled", lambda: True)
    monkeypatch.setattr(websearch, "search", search)
    return found


def call(n: int) -> tuple[str, dict]:
    return f"t{n}", {"query": f"q{n}"}


def test_searches_asked_for_at_once_count_each_and_past_the_last_it_is_told_to_answer(opus, searching):
    fake = opus(Reply([], stop="tool_use", content=[call(1), call(2), call(3)]), Reply(["3776メートルです。"]))
    assert parts() == ["3776メートルです。"]
    assert sorted(searching) == ["q1", "q2"]
    told = {r["toolUseId"]: r["content"][0]["text"] for r in results(fake.asked[1])}
    assert sorted(told) == ["t1", "t2", "t3"] and "ここまで" in told["t3"]  # each call is answered


def test_one_search_after_another_and_an_answer_is_still_asked_for(opus, searching):
    fake = opus(
        Reply([], stop="tool_use", content=[call(1)]),
        Reply([], stop="tool_use", content=[call(2)]),
        Reply([], stop="tool_use", content=[call(3)]),
        Reply(["はい。"]),
    )
    assert parts() == ["はい。"] and searching == ["q1", "q2"]
    assert "ここまで" in results(fake.asked[3])[0]["content"][0]["text"]


def test_one_that_never_stops_using_its_tools_is_asked_no_more(opus, searching):
    fake = opus(*(Reply([], stop="tool_use", content=[call(n)]) for n in range(20)))
    assert parts() == ["うまく答えをまとめられなかった。"]
    assert len(fake.asked) == expert.TURNS


def test_what_was_written_before_a_search_is_not_joined_to_the_answer(opus, searching):
    opus(Reply(["調べてみる"], stop="tool_use", content=[call(1)]), Reply(["3776メートルです。"]))
    assert parts() == ["3776メートルです。"]


def test_stopped_with_nothing_written_the_voice_still_has_a_word(opus):
    opus(Reply([], stop="max_tokens"))
    assert parts() == ["うまく答えをまとめられなかった。"]


def test_what_it_says_before_searching_is_not_said_as_the_answers_beginning(opus, monkeypatch):
    async def search(query: str) -> str:
        return "結果: 晴れ"

    monkeypatch.setattr(websearch, "enabled", lambda: True)
    monkeypatch.setattr(websearch, "search", search)
    call = ("t1", {"query": "東京 天気"})
    opus(Reply(["調べてみるね。"], stop="tool_use", content=[call]), Reply(["今日は晴れ。", "傘はいらない。"]))
    assert parts() == ["今日は晴れ。", "傘はいらない。"]


def test_able_to_search_and_not_searching_its_first_sentence_still_comes_alone(opus, monkeypatch):
    monkeypatch.setattr(websearch, "enabled", lambda: True)
    opus(Reply(["3776メートルです。", "日本でいちばん高い。"]))
    assert parts() == ["3776メートルです。", "日本でいちばん高い。"]
    opus(Reply(["3776メートルです。"]))
    assert parts() == ["3776メートルです。"]


class Waiting(Opus):
    """Writes its first sentence, and then no more until it is let go of: ``open`` while its answer is being made."""

    def __init__(self):
        super().__init__()
        self.open = False

    async def stream(self, *args: Any, **kwargs: Any):
        self.open = True
        try:
            yield {"messageStart": {"role": "assistant"}}
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": "3776メートルです。日本で"}}}
            await asyncio.Event().wait()  # the rest never comes
        finally:
            self.open = False


def test_let_go_of_after_its_first_sentence_the_model_is_asked_no_more(monkeypatch):
    fake = Waiting()
    monkeypatch.setattr(expert, "_model", lambda: fake)

    async def first_only():
        answer = expert.think(TURNS)
        first, while_answering = await anext(answer), fake.open
        await answer.aclose()  # whoever listened went away
        return first, while_answering, fake.open  # as it is by then, not when the loop is done with

    assert asyncio.run(first_only()) == ("3776メートルです。", True, False)


def test_whoever_waits_for_the_rest_is_cancelled_and_the_model_is_asked_no_more(monkeypatch):
    fake = Waiting()
    monkeypatch.setattr(expert, "_model", lambda: fake)

    async def cancelled_waiting():
        got: list[str] = []

        async def listen():
            async for part in expert.think(TURNS):
                got.append(part)

        listener = asyncio.ensure_future(listen())
        async with asyncio.timeout(2):
            while not got:
                await asyncio.sleep(0)
        while_answering = fake.open
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
        return got, while_answering, fake.open, listener.cancelled()

    assert asyncio.run(cancelled_waiting()) == (["3776メートルです。"], True, False, True)
