"""The expert: its answer in two parts, a search in between, and what is said when it cannot answer."""

import asyncio
from types import SimpleNamespace

import pytest

from duplex_voice import expert, llm, websearch

TURNS = [{"role": "user", "text": "富士山の高さは"}, {"role": "assistant", "text": "えっと"}, {"role": "user", "text": ""}]


class Reply:
    """One answer of the model's, as the SDK streams it: ``deltas`` of text, then the whole message."""

    def __init__(self, deltas, stop="end_turn", content=()):
        self.deltas, self.final = deltas, SimpleNamespace(stop_reason=stop, content=list(content))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    @property
    async def text_stream(self):
        for delta in self.deltas:
            if isinstance(delta, Exception):
                raise delta
            yield delta

    async def get_final_message(self):
        return self.final


class Opus:
    """Stands in for the model that thinks: answers each request with the next of ``replies``."""

    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self.stream))

    def stream(self, **request):
        self.asked.append({**request, "messages": list(request["messages"])})
        return self.replies.pop(0)


@pytest.fixture
def opus(monkeypatch):
    def use(*replies) -> Opus:
        fake = Opus(*replies)
        monkeypatch.setattr(llm, "client", lambda: fake)
        return fake

    return use


def parts(turns=TURNS, question="", tell=None) -> list[str]:
    async def all_of_it():
        return [part async for part in expert.think(turns, question, tell=tell)]

    return asyncio.run(all_of_it())


def test_the_first_sentence_comes_alone_and_the_rest_in_one_piece(opus):
    fake = opus(Reply(["3776メー", "トルです。日本で", "いちばん高い。", "山梨と静岡にある。"]))
    assert parts() == ["3776メートルです。", "日本でいちばん高い。山梨と静岡にある。"]
    asked = fake.asked[0]["messages"][0]["content"]
    assert "相手: 富士山の高さは\n話す係: えっと" in asked  # a turn without words is left out
    assert "話す係からの質問" not in asked


def test_an_answer_of_one_sentence_is_one_part(opus):
    opus(Reply(["3776メートルです。"]))
    assert parts() == ["3776メートルです。"]


def test_the_question_the_voice_asked_goes_with_the_transcript(opus):
    fake = opus(Reply(["はい。"]))
    parts(question="富士山の高さは？")
    assert fake.asked[0]["messages"][0]["content"].endswith("話す係からの質問: 富士山の高さは？")
    assert fake.asked[0]["tools"] == []  # no web search unless it was set up


def test_it_searches_and_then_answers(opus, monkeypatch):
    found = []

    async def search(query: str) -> str:
        found.append(query)
        return "結果: 3776 m"

    monkeypatch.setattr(websearch, "enabled", lambda: True)
    monkeypatch.setattr(websearch, "search", search)
    call = SimpleNamespace(type="tool_use", id="t1", input={"query": "富士山 標高"})
    fake = opus(Reply([], stop="tool_use", content=[call]), Reply(["3776メートルです。"]))
    told: list[str] = []
    assert parts(tell=told.append) == ["3776メートルです。"]
    assert found == ["富士山 標高"] and told == ["Web を検索: 富士山 標高"]
    assert fake.asked[0]["tools"] == [websearch.TOOL]
    assert fake.asked[1]["messages"][-1]["content"] == [{"type": "tool_result", "tool_use_id": "t1", "content": "結果: 3776 m"}]


def test_when_it_cannot_be_asked_the_voice_still_has_something_to_say(opus):
    opus(Reply([RuntimeError("no connection")]))
    told: list[str] = []
    assert parts(tell=told.append) == ["いま調べられなかった。"]
    assert told == ["Opus に聞けなかった: no connection"]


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


def call(n: int) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=f"t{n}", input={"query": f"q{n}"})


def test_searches_asked_for_at_once_count_each_and_then_it_may_only_answer(opus, searching):
    fake = opus(Reply([], stop="tool_use", content=[call(1), call(2), call(3)]), Reply(["3776メートルです。"]))
    assert parts() == ["3776メートルです。"]
    assert searching == ["q1", "q2"]
    results = fake.asked[1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2", "t3"] and "ここまで" in results[2]["content"]  # each call is answered
    assert "tool_choice" not in fake.asked[0] and fake.asked[1]["tool_choice"] == {"type": "none"}


def test_one_search_after_another_and_an_answer_is_still_asked_for(opus, searching):
    fake = opus(Reply([], stop="tool_use", content=[call(1)]), Reply([], stop="tool_use", content=[call(2)]), Reply(["はい。"]))
    assert parts() == ["はい。"] and searching == ["q1", "q2"]
    assert "tool_choice" not in fake.asked[1] and fake.asked[2]["tool_choice"] == {"type": "none"}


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
    call = SimpleNamespace(type="tool_use", id="t1", input={"query": "東京 天気"})
    opus(Reply(["調べてみるね。"], stop="tool_use", content=[call]), Reply(["今日は晴れ。", "傘はいらない。"]))
    assert parts() == ["今日は晴れ。", "傘はいらない。"]


def test_able_to_search_and_not_searching_its_first_sentence_still_comes_alone(opus, monkeypatch):
    monkeypatch.setattr(websearch, "enabled", lambda: True)
    opus(Reply(["3776メートルです。", "日本でいちばん高い。"]))
    assert parts() == ["3776メートルです。", "日本でいちばん高い。"]
    opus(Reply(["3776メートルです。"]))
    assert parts() == ["3776メートルです。"]
