"""The expert: Claude Opus, thinking behind a voice model.

A voice model (GPT-Live, Nova Sonic) answers at once but knows little and reasons poorly, so what needs knowing or
working out it hands over. Opus reads the transcript so far and writes the facts, and the voice model says them in
its own way.

It is a Strands agent: the model, and the tools it may use on the way to its answer (``tools``). A tool is a function
(``strands.tool``) put in that list; asking, running what it calls and asking again are the agent's.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any

from strands import Agent
from strands.models.anthropic import AnthropicModel
from strands.types.exceptions import MaxTokensReachedException

from . import llm, websearch

PROMPT = """あなたは音声会話の裏で考える係です。話す係は別にいて、あなたの書いたものを自分の口調で相手に伝えます。

- 会話の書き起こしを読み、相手の最後の求めに答える。書き起こしは音声認識の結果なので、誤りや途切れは文脈で補う。
- かっこ書きの「別の聞き取り」は、同じ発言を別の音声認識が聞いたもの。どちらも間違えることがあるので、合わせて読んで何と言ったのかを判断する。話す係からの質問は片方の聞き取りだけをもとにしているので、食い違うときは書き起こしを優先する。
- 最初の文で答えを言い切り、続けてその要になる事実だけを書く。日本語で、全部で2、3文まで。前置き、言い換え、まとめは書かない。
- 記号、箇条書き、かっこ書きは使わない。
- 求めがはっきりしないときは、何を確かめればよいかを1文で書く。

現在の日時: {now}"""

_SEARCH = """

Web 検索:
- 自分の知識は少し前で止まっている。新しい製品や出来事、最近の数値、知らない名前、確かでないことは、答える前に web_search で確かめる。
- 常識や計算で答えられることには検索しない。検索は多くても2回まで。
- 検索する前には何も書かない。検索結果を読んだあとで、答えだけを書く。出典の名前やURLは書かない。"""

_SENTENCE = re.compile(r"[。！？!?]")


TURNS = 6  # times the model is asked for one answer, at most: what it calls in between is run each time


def tools() -> list[Any]:
    """What the expert may use: each a function, told of in its own words (its docstring)."""
    return [websearch.web_search] if websearch.enabled() else []


def _model() -> AnthropicModel:
    """Opus, through the process's client: wherever that goes (Anthropic's API, by key or federated; Bedrock)."""
    params: dict[str, Any] = {"output_config": {"effort": "low"}}
    if llm.FALLBACK:  # Anthropic's own, and in beta: asked for as the plain messages API takes what it does not know
        params |= {
            "extra_headers": {"anthropic-beta": ",".join(llm.FALLBACK["betas"])},
            "extra_body": {"fallbacks": llm.FALLBACK["fallbacks"]},
        }
    # max_tokens: thinking counts toward it; the prompt sets the reply's length
    return AnthropicModel(client=llm.client(), model_id=llm.DEEP, max_tokens=8000, params=params)


@contextlib.asynccontextmanager
async def _asked(agent: Agent, asked: str, state: dict[str, Any]) -> AsyncGenerator[Callable[[], Awaitable[Any]]]:
    """The agent at work on ``asked``, in a task of its own: what is given answers with its next event, with None at
    the end, or with what went wrong.

    A task, so that letting go in the middle of an answer (whoever listens went away) stops it there and then, the
    request to the model with it: the agent's stream is generators within generators, and closing the outermost
    leaves the rest to be closed whenever they are collected, in another context than the one they began in.
    """
    events: asyncio.Queue[Any] = asyncio.Queue()

    async def work() -> None:
        async for event in agent.stream_async(asked, invocation_state=state, limits={"turns": TURNS}):
            events.put_nowait(event)

    task = asyncio.ensure_future(work())
    task.add_done_callback(lambda _: events.put_nowait(None))

    async def following() -> Any:
        event = await events.get()
        if event is None:
            task.result()  # what went wrong, if anything did
        return event

    try:
        yield following
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def think(turns: list[dict], question: str = "", tell: Callable[[str], None] | None = None) -> AsyncGenerator[str]:
    """Opus on what the voice model handed over, from the transcript so far (``turns``: ``[{"role", "text"}]``).

    Two parts at most: the first sentence as soon as it is written, so the
    voice has something to say, then the rest in one piece. ``tell(text)``: what
    is being done meanwhile, for the page to show.
    """
    script = "\n".join(f"{'相手' if t['role'] == 'user' else '話す係'}: {t['text']}" for t in turns if t.get("text"))
    last = next((t["text"] for t in reversed(turns) if t["role"] == "user"), "")
    began = time.monotonic()
    print(f"delegate   <- {question or last}", flush=True)

    def said(text: str) -> str:
        print(f"  {time.monotonic() - began:5.2f} s  [opus] {text}", flush=True)
        return text

    def note(text: str) -> None:
        """What a tool is doing: to the log, and to the page."""
        print(f"  {time.monotonic() - began:5.2f} s  {text}", flush=True)
        if tell:
            tell(text)

    usable = tools()
    system = PROMPT.format(now=llm.now()) + (_SEARCH if websearch.enabled() else "")
    asked = f"会話の書き起こし:\n{script}" + (f"\n\n話す係からの質問: {question}" if question else "")
    written, first = "", False
    # A first sentence written while it may still use a tool is kept back for a moment: it may be only what it says
    # before searching ("調べてみるね。"), which is not the answer and is not to be said as its beginning.
    held = ""
    # What its tools are told of this answer (``tool_context.invocation_state``): how to say what they do, and how
    # many searches are left of it.
    state: dict[str, Any] = {"note": note, "searches": websearch.SEARCHES}
    stopped = ""
    try:
        # (No trying again after a long wait, which is the agent's way with a model too busy: the voice is waiting.
        # The client tries twice more by itself, after waits of its own.)
        agent = Agent(model=_model(), system_prompt=system, tools=usable, callback_handler=None, retry_strategy=None)
        async with _asked(agent, asked, state) as events:
            while True:
                try:
                    event = await events()
                except MaxTokensReachedException:
                    stopped = "max_tokens"  # what it had written by then stands
                    break
                if event is None:
                    break
                if "data" in event:
                    written += event["data"]
                    end = _SENTENCE.search(written)
                    if not first and not held and end and written[: end.end()].strip():
                        sentence, written = written[: end.end()].strip(), written[end.end() :]
                        if usable:
                            held = sentence
                        else:
                            first = True
                            yield said(sentence)
                    if held and written.strip():  # it goes on writing: an answer, and this was its beginning
                        first, sentence, held = True, held, ""
                        yield said(sentence)
                elif "message" in event and any("toolUse" in block for block in event["message"]["content"]):
                    written = held = ""  # what it wrote before using a tool is not the answer
                elif "result" in event:
                    stopped = event["result"].stop_reason
        if held:  # all it wrote
            first, sentence, held = True, held, ""
            yield said(sentence)
        if stopped == "refusal":
            written, first = ("" if first else "その内容には答えられない。"), True
        if written.strip():
            yield said(written.strip())
        elif not first:  # it stopped with nothing written: the voice is not left without a word
            print(f"delegate ended with nothing ({stopped})", flush=True)
            yield said("うまく答えをまとめられなかった。")
    except Exception as error:  # noqa: BLE001 - the voice still has to say something
        print(f"delegate failed: {error}", flush=True)
        if tell:
            tell(f"Opus could not be asked: {error}")
        if not first:
            yield said("いま調べられなかった。")
