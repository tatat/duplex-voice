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

from strands import Agent, tool
from strands.models.anthropic import AnthropicModel
from strands.types.exceptions import MaxTokensReachedException
from strands.types.tools import ToolContext

from . import files, llm, sandbox, websearch

PROMPT = """あなたは音声会話の裏で考える係です。話す係は別にいて、あなたの書いたものを自分の口調で相手に伝えます。

- 会話の書き起こしを読み、相手の最後の求めに答える。書き起こしは音声認識の結果なので、誤りや途切れは文脈で補う。
- かっこ書きの「別の聞き取り」は、同じ発言を別の音声認識が聞いたもの。どちらも間違えることがあるので、合わせて読んで何と言ったのかを判断する。話す係からの質問は片方の聞き取りだけをもとにしているので、食い違うときは書き起こしを優先する。
- 「（文字で入力）」が付いた発言は、相手が文字で書いたもの。書かれたとおりに読む。
- 最初の文で答えを言い切り、続けてその要になる事実だけを書く。日本語で、全部で2、3文まで。前置き、言い換え、まとめは書かない。
- 答えの文には、記号、箇条書き、かっこ書きを使わない。声で読まれる。
- 求めがはっきりしないときは、何を確かめればよいかを1文で書く。

現在の日時: {now}"""

_SEARCH = """

Web 検索:
- 自分の知識は少し前で止まっている。新しい製品や出来事、最近の数値、知らない名前、確かでないことは、答える前に web_search で確かめる。
- 常識や計算で答えられることには検索しない。検索は多くても2回まで。
- 検索する前には何も書かない。検索結果を読んだあとで、答えだけを書く。出典の名前やURLは書かない。"""

_CHAT = """

チャット:
- 相手の画面には文字のチャットがある。表、一覧、コード、手順、URL など、声では伝えにくいものは write_chat で書く。Markdown として表示される。声で言えば済む短い答えには使わない。
- チャットに書いたときも、最後に答えの文を必ず書く。書いた内容は繰り返さず、要点と、チャットに書いたことを1、2文で言う。"""

_FILES = """

ファイル:
- 書き起こしの event に、会話に添付されたファイルが id つきで出る。中身は read_file で読む。
- attach_file でテキストのファイルを作って添付できる。相手が保存して使うもの（長い文書、CSV、コード）に使い、読むだけのものは write_chat で書く。
- ファイルを読んだり添付したりしたときも、最後に答えの文を必ず書く。"""

_SCRIPTS = """
- 計算、集計、グラフの作成、テキストでも画像でもないファイルの処理は run_script で行う。添付の id を files に渡すと in/ に置かれる。多くても4回まで。
- スクリプトが OUT（実行ごとのディレクトリ、out/1 など）に書いたファイルは、そのままでは相手に見えない。相手に渡すものだけを attach_file の path で添付する。途中の結果や作り直す前のものは添付しない。作り直したときは、最後の実行のパスを渡す。"""

_PAGES = """

見えている場所とキャラクター:
- 相手の画面には、話す係の体（小さな生きもの）とそのいる場所が見えている。相手がそれを別のものにしたい、作りたい、直したいと言ったときは、ask_builder で、それを作る係に頼む。頼む文には、相手の求めを落とさずに書く。
- 作るのには数分かかり、できると相手の画面が変わる。頼んだら、頼んだことと、数分かかることを答える。"""

WRITTEN = 20_000  # characters written in the chat at a time

_SENTENCE = re.compile(r"[。！？!?]")


TURNS = 10  # times the model is asked for one answer, at most: what it calls in between is run each time


@tool(context=True)
async def write_chat(markdown: str, tool_context: ToolContext) -> str:
    """チャットに書く。相手の画面に Markdown として表示され、読み上げられない。表、一覧、コード、手順など、声では伝えにくいものに使う。

    Args:
        markdown: 書く内容。Markdown。
    """
    if not markdown.strip():
        return "書く内容がない。"
    state = tool_context.invocation_state
    await state["talk"].wrote(markdown[:WRITTEN])
    state["note"]("チャットに書く")
    return "チャットに書いた。"


@tool(context=True)
async def ask_builder(request: str, tool_context: ToolContext) -> str:
    """相手に見えている、話す係の体とそのいる場所を、作り変えるように頼む。作る係が数分かけて作り、できると相手の画面が変わる。

    Args:
        request: 何にしてほしいか、どう直してほしいか。相手の求めを落とさずに書く。
    """
    state = tool_context.invocation_state
    state["note"]("ページを作る係に頼む")
    return state["talk"].writer.ask(request)


def tools(talk: Any = None) -> list[Any]:
    """What the expert may use: each a function, told of in its own words (its docstring). ``talk``: the conversation
    it answers in (Talk), which says what there is to use there: its chat, its files, somewhere to run scripts."""
    usable: list[Any] = [websearch.web_search] if websearch.enabled() else []
    if talk is not None:
        usable.append(write_chat)
        if talk.files:
            usable += [files.read_file, files.attach_file]
            if talk.sandbox:
                usable.append(sandbox.run_script)
        usable.append(ask_builder)
    return usable


def _about(usable: list[Any]) -> str:
    """What the expert is told of the tools it has."""
    return (
        (_SEARCH if websearch.web_search in usable else "")
        + (_CHAT if write_chat in usable else "")
        + (_FILES if files.read_file in usable else "")
        + (_SCRIPTS if sandbox.run_script in usable else "")
        + (_PAGES if ask_builder in usable else "")
    )


def _model(most: int = 16000, patience: float | None = None) -> AnthropicModel:
    """Opus, through the process's client: wherever that goes (Anthropic's API, by key or federated; Bedrock).
    ``most``: the tokens of one reply, thinking and what it writes for its tools with them. ``patience``: seconds a
    request may take, where that is longer than the client's own (which is a voice's, waiting for an answer)."""
    params: dict[str, Any] = {"output_config": {"effort": "low"}}
    if llm.FALLBACK:  # Anthropic's own, and in beta: asked for as the plain messages API takes what it does not know
        params |= {
            "extra_headers": {"anthropic-beta": ",".join(llm.FALLBACK["betas"])},
            "extra_body": {"fallbacks": llm.FALLBACK["fallbacks"]},
        }
    # max_tokens: thinking counts toward it, and so does what it writes for its tools (a script, a page of the chat);
    # the prompt sets the reply's length
    client = llm.client().with_options(timeout=patience) if patience else llm.client()
    return AnthropicModel(client=client, model_id=llm.DEEP, max_tokens=most, params=params)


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


async def think(turns: list[dict], question: str = "", tell: Callable[[str], None] | None = None, talk: Any = None) -> AsyncGenerator[str]:
    """Opus on what the voice model handed over, from the transcript so far (``turns``: ``[{"role", "text"}]``).

    Two parts at most: the first sentence as soon as it is written, so the
    voice has something to say, then the rest in one piece. ``tell(text)``: what
    is being done meanwhile, for the page to show. ``talk``: the conversation this
    is asked in (Talk), where it may write in the chat and use the files.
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

    usable = tools(talk)
    system = PROMPT.format(now=llm.now()) + _about(usable)
    asked = f"会話の書き起こし:\n{script}" + (f"\n\n話す係からの質問: {question}" if question else "")
    written, first = "", False
    # A first sentence written while it may still use a tool is kept back for a moment: it may be only what it says
    # before searching ("調べてみるね。"), which is not the answer and is not to be said as its beginning.
    held = ""
    # What its tools are told of this answer (``tool_context.invocation_state``): how to say what they do, and how
    # many searches are left of it.
    state: dict[str, Any] = {"note": note, "searches": websearch.SEARCHES, "runs": sandbox.RUNS, "talk": talk}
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
