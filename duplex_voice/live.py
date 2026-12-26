"""GPT-Live: OpenAI's full-duplex voice model talks, Claude Opus thinks behind it (expert.py).

It is the engine of a room's conversation (``Live``, a speaker.py ``Speaker``): the page talks to the room as it does
with any engine. Its voice goes through this server (a WebSocket to the model), or, over WebRTC, straight between
the page and the model: this server then begins the session with the page's offer and attaches to it with a second
connection, on which it reads what is said and adds what the model is to know and to say, as it does on the first.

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
from typing import Any

import aiohttp

from . import character
from .speaker import Listener, Unsupported
from .voice import PACES, PAGES, chat

SESSIONS = "https://api.openai.com/v1/live/sessions"
KEYCHAIN = "duplex-voice-openai"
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


def _config(model: str, voice: str, persona: str, pace: str, body: str, files: bool = False) -> dict:
    """A session: who the voice is, and which voice."""
    return {
        "model": model,
        "instructions": _INSTRUCTIONS.format(persona=persona, pace=PACES[pace]) + chat(files) + PAGES + body,
        "audio": {"output": {"voice": voice}},
        "delegation": {"type": "client"},
    }


KEPT = 2000  # characters of a turn that the model is told when it begins
_SENTENCE = re.compile(r"[。！？!?]")


class Live:
    """GPT-Live as the engine of a conversation (speaker.py): over a WebSocket from this server, or attached to a
    session whose voice the page exchanges with the model by itself (``Brief.direct``).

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
        self.direct = False  # the page exchanges its voice with the model by itself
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
        self.direct = brief.direct is not None
        key = await api_key()
        if not key:
            raise RuntimeError("OpenAI の API キーがサーバーに設定されていません")
        history, summary = self.on.told()
        talk = self.on.talk
        session = _config(self.args.live_model, brief.voice, brief.persona, self.args.pace, character.body(talk.body.definition), bool(talk.files))
        if summary:
            session["instructions"] += f"\n\nこの会話の、前のほうの覚え書き:\n{summary}"
        session["input"] = _input(history)
        self.http = aiohttp.ClientSession()
        auth, sockets = {"Authorization": f"Bearer {key}"}, SESSIONS.replace("https://", "wss://")
        try:
            if brief.direct is None:
                session["audio"]["format"] = {"type": "audio/pcm", "rate": 24000}
                self.upstream = await self.http.ws_connect(sockets, headers=auth, max_msg_size=0, heartbeat=20)
                await self.upstream.send_json({"type": "session.start", "session": session})
            else:
                # The page's offer begins the session; this server attaches to it, and is told it has started as
                # on a connection of its own.
                begun = await self._begin(session, brief.direct, auth)
                self.on.direct(begun["transport"]["sdp"])
                self.upstream = await self.http.ws_connect(f"{sockets}/{begun['session']['id']}/attach", headers=auth, max_msg_size=0, heartbeat=20)
            async with asyncio.timeout(OPENING):
                async for message in self.upstream:
                    event = json.loads(message.data) if message.type == aiohttp.WSMsgType.TEXT else {}
                    if event.get("type") == "session.started":
                        how = "webrtc, attached" if self.direct else "websocket"
                        print(
                            f"live session {event['session']['id']}  {session['model']}  {brief.voice}  {how}  told {len(session['input'])} turns", flush=True
                        )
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

    async def _begin(self, session: dict, offer: str, auth: dict) -> dict:
        """A session whose voice goes between the page and the model (WebRTC): what the model answers the page's offer with."""
        assert self.http
        async with self.http.post(
            SESSIONS, json={"session": session, "transport": {"type": "webrtc", "sdp": offer}}, headers=auth, timeout=aiohttp.ClientTimeout(total=30)
        ) as response:
            try:
                result = await response.json(content_type=None)
            except ValueError:  # a gateway's page, not the API's answer
                result = None
            if response.status >= 300 or not isinstance(result, dict):
                failure = result.get("error") if isinstance(result, dict) else None
                raise RuntimeError(f"GPT-Live を始められません（{response.status}）: {failure.get('message') if isinstance(failure, dict) else None}")
            return result

    def facing(self, who: Any) -> None:
        """It hears one microphone after another as one: who is speaking it is told by nobody."""

    async def hear(self, pcm: bytes | None) -> None:
        if pcm is None or self.direct or not self.upstream or self.ended.done():
            return  # quiet need not be sent: the connection is kept by itself (and the page's voice may go by itself)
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

    async def typed(self, text: str, who: Any) -> None:
        """Told as what it is to know, with the word to answer it: that is how the model takes what is written."""
        if self.ended.done():
            raise ConnectionError("GPT-Live との接続が閉じている")
        writer = f"{who.name} (one of the people in the room)" if self.on.brief().many else "The user"
        self.on.unasked(False)
        await self._append("session.thinking.append", None, f"{writer} typed in the chat: {json.dumps(text, ensure_ascii=False)}. Reply aloud now.")
        if self.ended.done():  # as it was being sent
            raise ConnectionError("GPT-Live との接続が切れた")

    async def happened(self, text: str) -> None:
        """It speaks when the user has, and of what it is told to say: let go by."""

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
                    if not self.direct:  # (attached, its voice is shown here too: the page has it from the model)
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
                    self.on.tell(f"GPT-Live sent an error: {str((event.get('error') or {}).get('message'))[:200]}")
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
        self.on.tell("Asking Opus", key)
        try:
            async with self.on.talk.asking():
                # The last words of the question may be written after it is handed over: until none has come for a moment.
                began = time.monotonic()
                while time.monotonic() < min(began + 1.5, max(began, self.heard_at) + SETTLE):
                    await asyncio.sleep(0.05)
                async with contextlib.aclosing(self.on.think("")) as parts:
                    async for part in parts:
                        if not asked["answer"]:
                            self.on.tell("Opus answered; GPT-Live says it", key, done=True)
                            self.pending += 1
                            self.given = asked  # of what it says next, once: the rest of the answer is added to the same
                        asked["answer"] += part
                        await self._append("session.commentary.append", delegation, part)
        finally:
            if asked["answer"]:
                self.pending -= 1
            else:
                self.on.tell("Opus did not answer", key, done=True)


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
