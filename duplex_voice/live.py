"""GPT-Live: OpenAI's full-duplex voice model talks, Claude Opus thinks behind it (expert.py).

The page reaches GPT-Live through this server (a WebSocket, passed along) or by
itself over WebRTC. This server starts the session (the OpenAI key stays here)
and answers what the voice model delegates: the page sends the transcript so
far, Opus writes the facts, and the page hands them to the voice model to say.
It also moves the creature in the page's room (Creature), on what passes between
the page and the model: over WebRTC, where that passes it by, the page tells it.

The OpenAI key comes from ``OPENAI_API_KEY``, or from the macOS keychain item
``duplex-voice-openai``.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import time
import uuid
from collections.abc import Coroutine
from typing import Any

import aiohttp
from aiohttp import web

from . import character, expert, transcript
from .talk import Talk
from .voice import PACES, PERSONA

SESSIONS = "https://api.openai.com/v1/live/sessions"
KEYCHAIN = "duplex-voice-openai"
GONE = 0.5  # how often a page being answered is looked for, in seconds
VOICES = [("harema", "harema（女性）"), ("shida", "shida（男性）"), ("marin", "marin（既定・英語圏）")]
_INSTRUCTIONS = """{persona}

- 日本語で話す。
- 話し言葉で、短く答える。会話のキャッチボールなので、一度にたくさん話さない。
- {pace}
- 知識、計算、調べもの、考える必要のある質問は、自分で答えずに裏の係に任せる。雑談や相づちは自分で返す。
- 裏の係から届いた内容は、言い足さずに、自分の口調で短く伝える。"""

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
    voice = next((known for known, _ in VOICES if known == asked.get("voice")), VOICES[0][0])
    persona = asked.get("persona")
    return {
        "model": model,
        "instructions": _INSTRUCTIONS.format(persona=(persona.strip() if isinstance(persona, str) else "") or PERSONA, pace=PACES[pace]) + character.BODY,
        "audio": {"output": {"voice": voice}},
        "delegation": {"type": "client"},
    }


OVER = "delegation.over"  # from the page, for this server only: a question handed over is no longer being answered
FROM_PAGE = {"session.commentary.append", OVER}  # what a page sends that the creature is moved by
ASKED = 16  # as many questions as are held to be open
# Of what a page says was said, so much is taken at a time (characters), and so many turns kept: it is not taken at its word.
KEPT, TURNS = 2000, 400
_SENTENCE = re.compile(r"[。！？!?]")
# What is kept here of the conversations going on, by a name each page is told: what a page hands over to Opus is
# answered from it, where it is (it has what happened in the room too, which the page's own transcript has not).
TALKS: dict[str, Talk] = {}


class Creature:
    """What this server keeps of one conversation with GPT-Live (talk.py): what was said, and the creature in its
    page's room, which is decided here and told to the page.

    ``event`` is given what passes between the page and the model, either way: what is heard and said is kept, and
    moves the creature nowhere (it talks from wherever it is); a question handed over sends it to the desk (it is no
    longer waited for once the answer begins to be passed on); and Haiku reads each sentence said for something to
    go and do.
    """

    def __init__(self, send) -> None:
        self.send = send
        self.talk = Talk(send)
        self.body, self.director = self.talk.body, self.talk.director
        self.asked: set[str] = set()  # the questions handed over and not yet answered
        self.id = uuid.uuid4().hex

    async def start(self) -> None:
        TALKS[self.id] = self.talk
        await self.send({"type": "talk.started", "id": self.id})
        await self.send(self.body.state())
        await self.talk.start()

    async def close(self) -> None:
        TALKS.pop(self.id, None)
        await self.talk.close()

    def _kept(self, turn: dict) -> None:
        """No more is kept of a turn gone on with, or of the conversation, than so much: its last."""
        for of in ("text", "sonic"):
            if of in turn:
                turn[of] = turn[of][-KEPT:]
        del self.talk.turns[:-TURNS]

    async def event(self, event: dict) -> None:
        kind, delta = event.get("type"), event.get("delta")
        if kind == "session.input_transcript.delta" and isinstance(delta, str):
            self._kept(self.talk.heard(delta[:KEPT]))
        elif kind == "session.output_transcript.delta" and isinstance(delta, str):
            self._kept(self.talk.note("assistant", delta[:KEPT]))
            self.body.said(delta)
            # Its words come a few characters at a time: Haiku is asked as a sentence ends.
            if _SENTENCE.search(delta):
                self.talk.direct()
        elif kind == "session.delegation.created":
            delegation = event.get("delegation")
            if isinstance(delegation, dict) and delegation.get("target") == "client" and isinstance(delegation.get("id"), str):
                if len(self.asked) >= ASKED:  # more than a conversation has: the oldest are taken to be over
                    self.asked.clear()
                self.asked.add(delegation["id"])
                await self.body.asking(True)
        elif kind in ("session.commentary.append", OVER):
            self.asked.discard(str(event.get("delegation_id")))
            if not self.asked:
                await self.body.asking(False)

    async def given(self, text: str, of: set[str] | None = None) -> dict | None:
        """``event``, on a message as it came (of the kinds ``of`` only, where it is given: a page is not taken at
        its word for what the model says); what does not read as one is nobody's, and what goes wrong with it is not
        the conversation's to end on. The message as read, or None."""
        try:
            event = json.loads(text)
        except ValueError:
            return None
        if not isinstance(event, dict):
            return None
        if of is not None and event.get("type") not in of:
            return event
        try:
            await self.event(event)
        except ConnectionError:
            raise  # the page has gone
        except Exception as error:  # noqa: BLE001 - the conversation goes on without it
            print(f"  (the creature was not moved: {type(error).__name__}: {error})", flush=True)
        return event


def _in_turn(*sends):
    """Each of ``sends``, and only one of them at a time: a page is written to by what comes down for it, by the
    creature's own life and by what moves the creature, each a task of its own."""
    writing = asyncio.Lock()

    def one(send):
        async def sent(data) -> None:
            async with writing:
                await send(data)

        return sent

    return [one(send) for send in sends]


async def _creature(request: web.Request) -> web.WebSocketResponse:
    """The creature of a conversation that goes over WebRTC, which this server does not see: the page passes on here
    what it is sent and what it sends (the events ``Creature`` reads), and is told where the creature is."""
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    creature = Creature(*_in_turn(ws.send_json))
    try:
        await creature.start()
        async for message in ws:
            if message.type == aiohttp.WSMsgType.TEXT:
                await creature.given(message.data)
    except ConnectionError:
        pass
    finally:
        await creature.close()
    return ws


async def _relay(request: web.Request) -> web.WebSocketResponse:
    """A session over WebSockets, passed along: lost packets are sent again, so nothing has to be patched over.

    Up: the page's microphone as binary PCM (16-bit, 24 kHz), and its commands as JSON.
    Down: the voice as binary PCM, and every other event as the JSON it came as; and, this server's own, what it
    calls its record of the conversation (``talk.started``) and where the creature is (``character.state``).
    """
    ws = web.WebSocketResponse(max_msg_size=4 * 1024 * 1024)
    await ws.prepare(request)
    try:
        asked = await ws.receive_json()
    except (TypeError, ValueError):  # not text, or not JSON
        asked = None
    if not isinstance(asked, dict):
        await ws.send_json({"type": "error", "error": {"message": "最初のメッセージが読めません。"}})
        return ws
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
        # The page is written to by what comes down and by the creature, which moves by itself too: one at a time.
        send_json, send_str, send_bytes = _in_turn(ws.send_json, ws.send_str, ws.send_bytes)
        creature = Creature(send_json)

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
                    event = await creature.given(message.data, FROM_PAGE)
                    if not (event and event.get("type") == OVER):
                        await upstream.send_str(message.data)

        async def down() -> None:
            async for message in upstream:
                if message.type != aiohttp.WSMsgType.TEXT:
                    continue
                if '"session.output_audio.delta"' in message.data[:200] or message.data.startswith('{"delta"'):
                    event = json.loads(message.data)
                    if event.get("type") == "session.output_audio.delta":
                        await send_bytes(base64.b64decode(event["delta"]))
                        continue
                elif '"session.started"' in message.data[:200]:
                    voice = session["audio"]["output"]["voice"]
                    print(f"live session {json.loads(message.data)['session']['id']}  {session['model']}  {voice}  websocket", flush=True)
                    await send_str(message.data)
                    await creature.start()  # after the page has been told the session is there
                    continue
                await send_str(message.data)
                await creature.given(message.data)

        tasks = [asyncio.ensure_future(up()), asyncio.ensure_future(down())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            ends = await asyncio.gather(*tasks, return_exceptions=True)
            await creature.close()  # before the page is written to again: nothing of the creature's is on its way then
            for ended in ends:
                if isinstance(ended, Exception) and not isinstance(ended, ConnectionError):  # not just one side gone
                    print(f"live session broke: {type(ended).__name__}: {ended}", flush=True)
                    if not ws.closed:
                        with contextlib.suppress(ConnectionError):
                            await ws.send_json({"type": "error", "error": {"message": f"GPT-Live との中継が切れました（{type(ended).__name__}）"}})
            await upstream.close()
    if not ws.closed:
        await ws.close()
    return ws


async def _asked(request: web.Request) -> dict:
    """What a page sent, which is to be a JSON object: refused before anything is done on it."""
    try:
        asked = await request.json()
    except ValueError:
        asked = None
    if not isinstance(asked, dict):
        raise web.HTTPBadRequest(text="a JSON object is asked for")
    return asked


def _turns(asked: dict) -> list[dict]:
    """The conversation a page sent along: only what reads as turns of it."""
    turns = asked.get("turns")
    return [
        {"role": turn["role"], "text": turn["text"]}
        for turn in (turns if isinstance(turns, list) else [])
        if isinstance(turn, dict) and turn.get("role") in ("user", "assistant") and isinstance(turn.get("text"), str)
    ]


def _reached(kept: Talk, turns: list[dict]) -> bool:
    """Whether what is kept here of a conversation has the last thing the page has of the user's saying."""
    # All the user is known to have said, either side, ends alike: the last turn alone would not tell a thing said
    # twice from the same thing said once.
    theirs, mine = (transcript.plain("".join(turn["text"] for turn in said if turn["role"] == "user")) for said in (turns, kept.turns))
    most = min(len(theirs), len(mine), 200)
    # (And no less of it is here than there, unless so much is alike that the rest has only been let go of here.)
    return not theirs or (most > 0 and theirs[-most:] == mine[-most:] and (len(mine) >= len(theirs) or most == 200))


async def _while_there[T](request: web.Request, work: Coroutine[Any, Any, T]) -> T:
    """``work``, for as long as the page that asked is there to be answered; ``ConnectionResetError`` once it is not.

    A handler goes on after its page has gone (aiohttp leaves it to), and a model being asked on its behalf would be
    asked to the end, and paid for, with nobody to hear the answer: a call that is ended takes its questions with it.
    """
    task = asyncio.ensure_future(work)
    try:
        while not task.done():
            if request.transport is None:
                raise ConnectionResetError("the page has gone")
            await asyncio.wait([task], timeout=GONE)
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _session(request: web.Request) -> web.Response:
    """Start a GPT-Live session from the page's SDP offer; answer with OpenAI's."""
    body = await _asked(request)
    if not isinstance(body.get("sdp"), str):
        return web.json_response({"error": "SDP がありません。"}, status=400)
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
        try:
            result = await response.json(content_type=None)
        except ValueError:  # a gateway's page, not the API's answer
            result = None
        if response.status >= 300 or not isinstance(result, dict):
            failure = result.get("error") if isinstance(result, dict) else None
            message = failure.get("message") if isinstance(failure, dict) else None
            print(f"live session failed: {response.status} {message}", flush=True)
            return web.json_response({"error": f"GPT-Live を始められません（{response.status}）: {message}"}, status=502)
    print(f"live session {(result.get('session') or {}).get('id')}  {args.live_model}  {session['audio']['output']['voice']}  webrtc", flush=True)
    return web.json_response(result)


async def _delegate(request: web.Request) -> web.StreamResponse:
    """What GPT-Live handed over, answered by Opus: one JSON line per part."""
    asked = await _asked(request)
    turns, kept = _turns(asked), TALKS.get(str(asked.get("talk")))
    if kept and not _reached(kept, turns):
        # Over WebRTC the page tells this server what is said on one connection and asks this on another: the
        # question may be here before the words it is about.
        print("  (what is kept here of the conversation has not the last words yet: answered from the page's own)", flush=True)
        kept = None
    response = web.StreamResponse(headers={"Content-Type": "application/x-ndjson", "Cache-Control": "no-store"})
    await response.prepare(request)

    async def answer() -> None:
        notes: list[str] = []
        # Closed here, whatever ends the answering: left to the collector, its request to the model would stay open.
        # From what is kept here of the conversation, where the page says which; else from what it sent along.
        async with contextlib.aclosing(kept.think(tell=notes.append) if kept else expert.think(turns, tell=notes.append)) as parts:
            async for text in parts:
                while notes:  # what was done before this part was written
                    await response.write((json.dumps({"activity": notes.pop(0)}, ensure_ascii=False) + "\n").encode())
                await response.write((json.dumps({"text": text}, ensure_ascii=False) + "\n").encode())
        await response.write_eof()

    try:
        await _while_there(request, answer())
    except ConnectionError:
        print("  (the page left before the answer was all given: opus is asked no further)", flush=True)
    return response


async def _log(request: web.Request) -> web.Response:
    """A line from the page: who said what, and how long the reply took."""
    print(str((await _asked(request)).get("line", ""))[:2000], flush=True)
    return web.json_response({})


def routes() -> list[web.RouteDef]:
    return [
        web.post("/api/live/session", _session),
        web.get("/ws/live", _relay),
        web.get("/ws/live/creature", _creature),
        web.post("/api/live/delegate", _delegate),
        web.post("/api/live/log", _log),
    ]
