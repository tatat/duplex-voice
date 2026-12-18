"""GPT-Live: OpenAI's full-duplex voice model talks, Claude Opus thinks behind it (expert.py).

Through this server it is the engine of a room's conversation (``Live``, a speaker.py ``Speaker``): the page talks
to the room as it does with any engine. Over WebRTC the page reaches GPT-Live by itself: this server starts the
session (the OpenAI key stays here) and answers what the voice model delegates (the page sends the transcript so
far, Opus writes the facts, and the page hands them to the voice model to say), and moves the creature in the page's
room (``Creature``) on what the page tells it of what passes between it and the model.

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
from .speaker import Listener, Unsupported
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

OPENING = 20.0  # seconds a session is given to start
APART = 0.5  # seconds after its last word from which words heard are another turn's, and not written late into its answer
SETTLE = 0.3  # seconds without a word heard after which a question handed over is taken to be whole
PAUSE = 1.5  # seconds without a word after which what the model has said so far is reported, sentence or not
PART = 300  # characters added to what the model knows at a time: it takes 500 tokens
TOLD_TURNS, TOLD_CHARS = 100, 4000  # of the conversation so far, what a session is told as it begins: it takes 128 messages, 8,192 tokens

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

    async def given(self, text: str) -> dict | None:
        """``event``, on a message as it came; what does not read as one is nobody's, and what goes wrong with it is
        not the conversation's to end on. The message as read, or None."""
        try:
            event = json.loads(text)
        except ValueError:
            return None
        if not isinstance(event, dict):
            return None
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


class Live:
    """GPT-Live as the engine of a conversation (speaker.py), over a WebSocket from this server.

    What it has as the interface asks: it is told something without answering aloud (``session.thinking.append``),
    takes the expert's answer a part at a time (``session.commentary.append``), and is given the conversation so far
    when it begins (``session.start``'s ``input``). What it has not, and what is done instead:

    - It calls no tools of the conversation's: Haiku moves the creature on what it says.
    - It says neither when someone begins or stops speaking nor when it is cut in on: an utterance is taken to be
      over when its words are written, and what has been played to the pages is left to play.
    - Its words come a few characters at a time: they are reported a sentence at a time.
    - It hears the room's microphones as one, and is not told who speaks: that others have come in it is told
      (``tell``) by the conversation.
    - Its instructions are the session's from its beginning, and it speaks only in its own voice: a meeting, or
      another voice reading for it, is refused (``Unsupported``).
    """

    def __init__(self, on: Listener, args) -> None:
        self.on, self.args = on, args
        self.hearing = False
        self.tasks: list[asyncio.Future] = []
        self.http: aiohttp.ClientSession | None = None
        self.upstream: aiohttp.ClientWebSocketResponse | None = None
        self.ended: asyncio.Future[BaseException] = asyncio.get_running_loop().create_future()
        self.allowance, self.at = 3.0, time.monotonic()  # of the microphone: see hear
        self.words = ""  # what it is saying, until a sentence of it is whole
        self.pause: asyncio.TimerHandle | None = None  # after which what it has said is reported, whole or not
        self.given: dict | None = None  # an answer of the expert's passed to it, until it next speaks
        self.pending = 0  # answers being passed to it
        self.heard_at = 0.0  # when it last wrote something it heard
        self.said_at = 0.0  # and something it says

    @property
    def busy(self) -> bool:
        return self.pending > 0

    async def open(self) -> None:
        brief = self.on.brief()
        if not brief.own_voice:
            raise Unsupported("GPT-Live は自分の声でしか話せない（別の声に読ませられない）")
        if brief.meeting:
            raise Unsupported("GPT-Live は会議モードにできない")
        key = await api_key()
        if not key:
            raise RuntimeError("OpenAI の API キーがサーバーに設定されていません")
        history, summary = self.on.told()
        session = _config(self.args.live_model, {"voice": brief.voice, "persona": brief.persona}, self.args.pace)
        session["audio"]["format"] = {"type": "audio/pcm", "rate": 24000}
        if summary:
            session["instructions"] += f"\n\nこの会話の、前のほうの覚え書き:\n{summary}"
        session["input"] = _input(history)
        self.http = aiohttp.ClientSession()
        try:
            self.upstream = await self.http.ws_connect(
                SESSIONS.replace("https://", "wss://"), headers={"Authorization": f"Bearer {key}"}, max_msg_size=0, heartbeat=20
            )
            await self.upstream.send_json({"type": "session.start", "session": session})
            async with asyncio.timeout(OPENING):
                async for message in self.upstream:
                    event = json.loads(message.data) if message.type == aiohttp.WSMsgType.TEXT else {}
                    if event.get("type") == "session.started":
                        print(f"live session {event['session']['id']}  {session['model']}  {brief.voice}  told {len(session['input'])} turns", flush=True)
                        break
                    if event.get("type") == "error":
                        raise RuntimeError(str((event.get("error") or {}).get("message")))
                else:
                    raise RuntimeError("the connection closed before the session started")
        except aiohttp.WSServerHandshakeError as error:
            await self.close()
            raise RuntimeError(f"GPT-Live を始められません（{error.status}）") from None
        except BaseException:
            await self.close()
            raise
        self.tasks = [asyncio.ensure_future(self._down())]

    def facing(self, who: Any) -> None:
        """It hears one microphone after another as one: who is speaking it is told by nobody."""

    async def hear(self, pcm: bytes | None) -> None:
        if pcm is None or not self.upstream or self.ended.done():
            return  # quiet need not be sent: the connection is kept by itself
        # The microphone may not come faster than it is spoken (1.2 times, bursts of 5 s): after a stall its backlog
        # would arrive at once, so what is over the allowance is dropped here.
        now, seconds = time.monotonic(), len(pcm) / 48000
        self.allowance, self.at = min(3.0, self.allowance + (now - self.at) * 1.1), now
        if seconds > self.allowance:
            return
        self.allowance -= seconds
        await self._send('{"type":"session.input_audio.append","audio":"' + base64.b64encode(pcm).decode() + '"}')

    def played(self, unit: object, done: bool) -> None:
        """Its voice comes as one stream, of which no piece is known to carry which words: none is given as a unit."""

    async def tell(self, text: str) -> None:
        await self._append("session.thinking.append", None, text)

    async def renew(self) -> None:
        raise Unsupported("GPT-Live は会話の途中で指示を変えられない")

    async def close(self) -> None:
        if self.pause:
            self.pause.cancel()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.upstream:
            await self.upstream.close()
        if self.http:
            await self.http.close()

    async def failed(self) -> BaseException:
        return await asyncio.shield(self.ended)

    def _over(self, reason: BaseException) -> None:
        if not self.ended.done():
            self.ended.set_result(reason)

    async def _send(self, text: str) -> None:
        assert self.upstream
        try:
            await self.upstream.send_str(text)
        except ConnectionError as error:
            self._over(error)

    async def _append(self, kind: str, delegation: str | None, text: str) -> None:
        """Something added to what the model knows, no more of it at a time than it takes (500 tokens)."""
        for at in range(0, len(text), PART):
            await self._send(
                json.dumps({"type": kind, "event_id": uuid.uuid4().hex, "delegation_id": delegation, "content": text[at : at + PART]}, ensure_ascii=False)
            )

    async def _down(self) -> None:
        """What the model sends: its voice, what it heard, what it says, what it hands over."""
        assert self.upstream
        try:
            async for message in self.upstream:
                if message.type != aiohttp.WSMsgType.TEXT:
                    continue
                event = json.loads(message.data)
                kind, delta = event.get("type"), event.get("delta")
                if kind == "session.output_audio.delta":
                    await self.on.voice(base64.b64decode(delta))
                elif kind == "session.input_transcript.delta" and isinstance(delta, str):
                    # (What it is saying meanwhile is not cut at this: what it heard is written late, into its answer.)
                    self.heard_at = time.monotonic()
                    if self.heard_at - self.said_at > APART:
                        await self._said()  # what it said before this, and has not ended with a mark: in its place
                    await self.on.heard(delta, self.on.whose())
                    self.on.speech(False)  # it does not say when an utterance is over: its answer is timed from its words
                elif kind == "session.output_transcript.delta" and isinstance(delta, str):
                    self.words += delta
                    self.said_at = time.monotonic()
                    if self.pause:
                        self.pause.cancel()
                    if _SENTENCE.search(delta):
                        await self._said(max(match.end() for match in _SENTENCE.finditer(self.words)))
                    if self.words:  # or when it has said no more for a while: not every sentence is ended with a mark
                        self.pause = asyncio.get_running_loop().call_later(PAUSE, lambda: self.on.spawn(self._said()))
                elif kind == "session.delegation.created":
                    delegation = event.get("delegation")
                    if isinstance(delegation, dict) and delegation.get("target") == "client" and isinstance(delegation.get("id"), str):
                        self.on.spawn(self._delegated(delegation["id"]))
                elif kind == "error":
                    print(f"live session error: {json.dumps(event.get('error'), ensure_ascii=False)[:300]}", flush=True)
                    self.on.tell(f"GPT-Live からエラーが届いた: {str((event.get('error') or {}).get('message'))[:200]}")
                elif kind == "session.closed":
                    await self._said()
                    self._over(RuntimeError(f"GPT-Live がセッションを閉じた（{event.get('reason')}）"))
            self._over(RuntimeError("GPT-Live との接続が閉じた"))
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - whatever it was, the engine cannot go on
            self._over(error)

    async def _said(self, upto: int | None = None) -> None:
        """What it has said since the last sentence, reported as one (``upto``: so much of it, the rest being the next's)."""
        words, self.words = self.words[:upto].strip(), self.words[upto:] if upto else ""
        if words:
            asked, self.given = self.given, None
            await self.on.saying(words, asked)

    async def _delegated(self, delegation: str) -> None:
        """A question handed over: the expert answers from the record, and each part is passed on as it comes."""
        key, asked = f"ask-{delegation}", {"question": "", "answer": ""}
        self.on.tell("Opus に質問している", key)
        try:
            async with self.on.talk.asking():
                # The last words of the question may be written after it is handed over: until none has come for a moment.
                began = time.monotonic()
                while time.monotonic() < min(began + 1.5, max(began, self.heard_at) + SETTLE):
                    await asyncio.sleep(0.05)
                async with contextlib.aclosing(self.on.think("")) as parts:
                    async for part in parts:
                        if not asked["answer"]:
                            self.on.tell("Opus の答えが届いた。GPT-Live が伝える", key, done=True)
                            self.pending += 1
                            self.given = asked  # of what it says next, once: the rest of the answer is added to the same
                        asked["answer"] += part
                        await self._append("session.commentary.append", delegation, part)
        finally:
            if asked["answer"]:
                self.pending -= 1
            else:
                self.on.tell("Opus の答えは届かなかった", key, done=True)


def _input(history: list[dict]) -> list[dict]:
    """The conversation so far as a session is told it when it begins: its last turns, within what it takes."""
    told: list[dict] = []
    room = TOLD_CHARS
    for turn in reversed(history[-TOLD_TURNS:]):
        text = turn["text"][:KEPT]
        if len(text) > room:
            break
        room -= len(text)
        kind = "input_text" if turn["role"] == "user" else "output_text"
        told.insert(0, {"role": turn["role"], "content": [{"type": kind, "text": text}]})
    while told and told[0]["role"] != "user":
        del told[0]
    return told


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
        web.get("/ws/live/creature", _creature),
        web.post("/api/live/delegate", _delegate),
        web.post("/api/live/log", _log),
    ]
