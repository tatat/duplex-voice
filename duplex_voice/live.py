"""GPT-Live: OpenAI's full-duplex voice model talks, Claude Opus thinks behind it.

The page connects its microphone and speaker to GPT-Live over WebRTC. This
server only starts the session (the OpenAI key stays here) and answers what the
voice model delegates: the page sends the transcript so far, Opus writes the
facts, and the page hands them to the voice model to say.

The OpenAI key comes from ``OPENAI_API_KEY``, or from the macOS keychain item
``duplex-voice-openai``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
from collections.abc import AsyncIterator
from typing import Any

import aiohttp
from aiohttp import web

from . import character, llm, websearch

SESSIONS = "https://api.openai.com/v1/live/sessions"
KEYCHAIN = "duplex-voice-openai"
VOICES = [("harema", "harema（女性）"), ("shida", "shida（男性）"), ("marin", "marin（既定・英語圏）")]
PACES = {
    "normal": "ふつうの速さで話す。",
    "fast": "早口ぎみに、テンポよく話す。間を空けすぎない。",
    "faster": "かなりの早口で、きびきびと話す。間はほとんど空けない。",
}
PERSONA = "あなたは気さくな話し相手です。くだけた口調で話します。"

_INSTRUCTIONS = """{persona}

- 日本語で話す。
- 話し言葉で、短く答える。会話のキャッチボールなので、一度にたくさん話さない。
- {pace}
- 知識、計算、調べもの、考える必要のある質問は、自分で答えずに裏の係に任せる。雑談や相づちは自分で返す。
- 裏の係から届いた内容は、言い足さずに、自分の口調で短く伝える。"""

_BACKEND = """あなたは音声会話の裏で考える係です。話す係は別にいて、あなたの書いたものを自分の口調で相手に伝えます。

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
_key: str | None = None


async def api_key() -> str:
    global _key
    if _key is None:
        _key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not _key:
        process = await asyncio.create_subprocess_exec(
            "security",
            "find-generic-password",
            "-s",
            KEYCHAIN,
            "-w",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await process.communicate()
        _key = out.decode().strip() if process.returncode == 0 else ""
    return _key


def _config(model: str, asked: dict, pace: str = "normal") -> dict:
    """The session a page asked for: who the voice is, and which voice."""
    voice = asked.get("voice") if asked.get("voice") in dict(VOICES) else VOICES[0][0]
    return {
        "model": model,
        "instructions": _INSTRUCTIONS.format(persona=(asked.get("persona") or "").strip() or PERSONA, pace=PACES[pace]) + character.BODY,
        "audio": {"output": {"voice": voice}},
        "delegation": {"type": "client"},
    }


async def _relay(request: web.Request) -> web.WebSocketResponse:
    """A session over WebSockets, passed along: lost packets are sent again, so nothing has to be patched over.

    Up: the page's microphone as binary PCM (16-bit, 24 kHz), and its commands as JSON.
    Down: the voice as binary PCM, and every other event as the JSON it came as.
    """
    ws = web.WebSocketResponse(max_msg_size=4 * 1024 * 1024)
    await ws.prepare(request)
    asked = await ws.receive_json()
    key = await api_key()
    if not key:
        await ws.send_json({"type": "error", "error": {"message": "OpenAI の API キーがサーバーに設定されていません。"}})
        return ws
    session = _config(request.app["args"].live_model, asked, request.app["args"].pace)
    session["audio"]["format"] = {"type": "audio/pcm", "rate": 24000}
    async with aiohttp.ClientSession() as http:
        try:
            upstream = await http.ws_connect(
                SESSIONS.replace("https://", "wss://"),
                headers={"Authorization": f"Bearer {key}"},
                max_msg_size=0,
                heartbeat=20,
            )
        except aiohttp.WSServerHandshakeError as error:
            print(f"live session failed: {error.status} {error.message}", flush=True)
            await ws.send_json({"type": "error", "error": {"message": f"GPT-Live を始められません（{error.status}）"}})
            return ws
        await upstream.send_json({"type": "session.start", "session": session})

        async def up() -> None:
            # The microphone may not come faster than it is spoken (1.2 times, bursts of 5 s):
            # after a stall its backlog would arrive at once, so what is over the allowance is dropped here.
            allowance, at = 3.0, time.monotonic()
            async for message in ws:
                if message.type == aiohttp.WSMsgType.BINARY:
                    now, seconds = time.monotonic(), len(message.data) / 48000
                    allowance, at = min(3.0, allowance + (now - at) * 1.1), now
                    if seconds > allowance:
                        continue
                    allowance -= seconds
                    await upstream.send_str('{"type":"session.input_audio.append","audio":"' + base64.b64encode(message.data).decode() + '"}')
                elif message.type == aiohttp.WSMsgType.TEXT:
                    await upstream.send_str(message.data)

        async def down() -> None:
            async for message in upstream:
                if message.type != aiohttp.WSMsgType.TEXT:
                    continue
                if '"session.output_audio.delta"' in message.data[:200] or message.data.startswith('{"delta"'):
                    event = json.loads(message.data)
                    if event.get("type") == "session.output_audio.delta":
                        await ws.send_bytes(base64.b64decode(event["delta"]))
                        continue
                elif '"session.started"' in message.data[:200]:
                    voice = session["audio"]["output"]["voice"]
                    print(f"live session {json.loads(message.data)['session']['id']}  {session['model']}  {voice}  websocket", flush=True)
                await ws.send_str(message.data)

        tasks = [asyncio.ensure_future(up()), asyncio.ensure_future(down())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await upstream.close()
    if not ws.closed:
        await ws.close()
    return ws


async def _session(request: web.Request) -> web.Response:
    """Start a GPT-Live session from the page's SDP offer; answer with OpenAI's."""
    body = await request.json()
    key = await api_key()
    if not key:
        return web.json_response({"error": "OpenAI の API キーがサーバーに設定されていません。"}, status=503)
    args = request.app["args"]
    session = _config(args.live_model, body, args.pace)
    async with (
        aiohttp.ClientSession() as http,
        http.post(
            SESSIONS,
            json={"session": session, "transport": {"type": "webrtc", "sdp": body["sdp"]}},
            headers={"Authorization": f"Bearer {key}"},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as response,
    ):
        result = await response.json(content_type=None)
        if response.status >= 300:
            message = (result.get("error") or {}).get("message") if isinstance(result, dict) else None
            print(f"live session failed: {response.status} {message}", flush=True)
            return web.json_response({"error": f"GPT-Live を始められません（{response.status}）: {message}"}, status=502)
    print(f"live session {result['session']['id']}  {args.live_model}  {session['audio']['output']['voice']}  webrtc", flush=True)
    return web.json_response(result)


async def think(turns: list[dict], question: str = "", tell=None) -> AsyncIterator[str]:
    """Opus on what the voice model handed over, from the transcript so far.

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

    system = _BACKEND.format(now=llm.now()) + (_SEARCH if websearch.enabled() else "")
    messages: list[Any] = [{"role": "user", "content": f"会話の書き起こし:\n{script}" + (f"\n\n話す係からの質問: {question}" if question else "")}]
    written, first = "", False
    try:
        for _ in range(4):  # an answer, or searches and then an answer
            async with llm.client().beta.messages.stream(
                model=llm.DEEP,
                max_tokens=8000,  # thinking counts toward it; the prompt sets the reply's length
                system=system,
                messages=messages,
                tools=[websearch.TOOL] if websearch.enabled() else [],
                output_config={"effort": "low"},
                **llm.FALLBACK,
            ) as stream:
                async for delta in stream.text_stream:
                    written += delta
                    end = _SENTENCE.search(written)
                    if not first and end and written[: end.end()].strip():
                        first = True
                        yield said(written[: end.end()].strip())
                        written = written[end.end() :]
                final = await stream.get_final_message()
            if final.stop_reason != "tool_use":
                break
            calls = [block for block in final.content if block.type == "tool_use"]
            for call in calls:
                print(f"  {time.monotonic() - began:5.2f} s  [search] {call.input.get('query', '')}", flush=True)
                if tell:
                    tell(f"Web を検索: {call.input.get('query', '')}")
            found = await asyncio.gather(*(websearch.search(str(call.input.get("query", ""))) for call in calls))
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
    except Exception as error:  # noqa: BLE001 - the voice still has to say something
        print(f"delegate failed: {error}", flush=True)
        if tell:
            tell(f"Opus に聞けなかった: {error}")
        if not first:
            yield said("いま調べられなかった。")


async def _delegate(request: web.Request) -> web.StreamResponse:
    """What GPT-Live handed over, answered by Opus: one JSON line per part."""
    turns = (await request.json()).get("turns") or []
    response = web.StreamResponse(headers={"Content-Type": "application/x-ndjson", "Cache-Control": "no-store"})
    await response.prepare(request)
    notes: list[str] = []
    async for text in think(turns, tell=notes.append):
        while notes:  # what was done before this part was written
            await response.write((json.dumps({"activity": notes.pop(0)}, ensure_ascii=False) + "\n").encode())
        await response.write((json.dumps({"text": text}, ensure_ascii=False) + "\n").encode())
    await response.write_eof()
    return response


async def _move(request: web.Request) -> web.Response:
    """What the creature in the page's room is to do on what GPT-Live said last (character.py): an event, or null."""
    turns = (await request.json()).get("turns") or []
    began = time.monotonic()
    moved = await character.direct(turns)
    if moved:
        print(f"  {time.monotonic() - began:5.2f} s  [move] {json.dumps({k: v for k, v in moved.items() if k != 'type'}, ensure_ascii=False)}", flush=True)
    return web.json_response(moved)


async def _log(request: web.Request) -> web.Response:
    """A line from the page: who said what, and how long the reply took."""
    print((await request.json()).get("line", ""), flush=True)
    return web.json_response({})


def routes() -> list[web.RouteDef]:
    return [
        web.post("/api/live/session", _session),
        web.get("/ws/live", _relay),
        web.post("/api/live/delegate", _delegate),
        web.post("/api/live/log", _log),
        web.post("/api/live/move", _move),
    ]
