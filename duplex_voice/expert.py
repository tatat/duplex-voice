"""The expert: Claude Opus, thinking behind a voice model.

A voice model (GPT-Live, Nova Sonic) answers at once but knows little and reasons poorly, so what needs knowing or
working out it hands over. Opus reads the transcript so far and writes the facts, searching the web if it may
(websearch.py), and the voice model says them in its own way.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncGenerator, Callable
from typing import Any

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


SEARCHES = 2  # as the prompt says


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

    system = PROMPT.format(now=llm.now()) + (_SEARCH if websearch.enabled() else "")
    messages: list[Any] = [{"role": "user", "content": f"会話の書き起こし:\n{script}" + (f"\n\n話す係からの質問: {question}" if question else "")}]
    written, first = "", False
    # A first sentence written while it may still search is kept back for a moment: it may be only what it says before
    # searching ("調べてみるね。"), which is not the answer and is not to be said as its beginning.
    held = ""
    searches = SEARCHES if websearch.enabled() else 0
    try:
        while True:  # an answer, or searches and then an answer
            # With its searches used up it has the tool still (what it asked stands in the messages) but may only answer.
            only: dict[str, Any] = {"tool_choice": {"type": "none"}} if websearch.enabled() and not searches else {}
            async with llm.client().beta.messages.stream(
                model=llm.DEEP,
                max_tokens=8000,  # thinking counts toward it; the prompt sets the reply's length
                system=system,
                messages=messages,
                tools=[websearch.TOOL] if websearch.enabled() else [],
                **only,
                output_config={"effort": "low"},
                **llm.FALLBACK,
            ) as stream:
                async for delta in stream.text_stream:
                    written += delta
                    end = _SENTENCE.search(written)
                    if not first and not held and end and written[: end.end()].strip():
                        sentence, written = written[: end.end()].strip(), written[end.end() :]
                        if searches:
                            held = sentence
                        else:
                            first = True
                            yield said(sentence)
                    if held and written.strip():  # it goes on writing: an answer, and this was its beginning
                        first, sentence, held = True, held, ""
                        yield said(sentence)
                final = await stream.get_final_message()
            if final.stop_reason != "tool_use" or not searches:
                if held:  # all it wrote
                    first, sentence, held = True, held, ""
                    yield said(sentence)
                break
            written = held = ""  # what it wrote before searching is not the answer
            calls = [block for block in final.content if block.type == "tool_use"]
            asked, searches = calls[:searches], searches - len(calls[:searches])  # asked for at once, they count each
            for call in asked:
                print(f"  {time.monotonic() - began:5.2f} s  [search] {call.input.get('query', '')}", flush=True)
                if tell:
                    tell(f"Web を検索: {call.input.get('query', '')}")
            found = await asyncio.gather(*(websearch.search(str(call.input.get("query", ""))) for call in asked))
            found += ["検索はここまで。いま分かっていることで答える。"] * (len(calls) - len(asked))
            messages += [
                {"role": "assistant", "content": final.content},
                {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": call.id, "content": text} for call, text in zip(calls, found, strict=True)],
                },
            ]
        if final.stop_reason == "refusal":
            written, first = ("" if first else "その内容には答えられない。"), True
        if written.strip():
            yield said(written.strip())
        elif not first:  # it stopped with nothing written: the voice is not left without a word
            print(f"delegate ended with nothing ({final.stop_reason})", flush=True)
            yield said("うまく答えをまとめられなかった。")
    except Exception as error:  # noqa: BLE001 - the voice still has to say something
        print(f"delegate failed: {error}", flush=True)
        if tell:
            tell(f"Opus に聞けなかった: {error}")
        if not first:
            yield said("いま調べられなかった。")
