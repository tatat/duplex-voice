"""One conversation over one WebSocket.

The user's turn is not waited out. Every short pause in the user's voice starts
a draft: the utterance so far is recognized, the fast model answers it and the
first phrase of that answer is synthesized. If the voice comes back the draft
is thrown away; if the quiet lasts, the draft is already most of the way to a
voice. How long the quiet must last depends on what was said: a question ends
the turn sooner than a sentence trailing off in "けど".

Browser -> server
    {"type": "start", "persona": str, "speaker": int, "backchannel": bool}
    binary: microphone, PCM16 mono at 24 kHz
    {"type": "played", "id": int, "done": bool}   a unit started / finished playing
    {"type": "stop"}

Server -> browser
    {"type": "state", "state": "idle" | "hearing" | "thinking"}
    {"type": "user", "text": str, "final": bool}
    {"type": "assistant_start"}
    binary: uint32 length, JSON {"id", "text", "model", "aside"}, PCM16 mono at 24 kHz
    {"type": "pause"} / {"type": "resume"} / {"type": "clear"}
    {"type": "timing", "wait": s, "asr": s, "commit_ms": ms, "model": str}
    {"type": "character.state", ...}   where the creature in the page's room is (talk.py; character.py, Body)
    {"type": "error", "message": str}
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
import re
import struct
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from . import character, llm
from .talk import Talk
from .text import BACKCHANNEL, NOISE, phrases, turn_state
from .tts import SAMPLE_RATE
from .vad import Endpointer

# Short sounds synthesized ahead, by what they are for.
CLIPS = {
    "filler": ("えーっと", "うーん", "そうだなあ"),  # nothing to say yet
    "nod": ("うん", "うんうん", "へえ"),  # "go on", while the user speaks
    # The first word of a reply, picked from what the user said:
    "think": ("えっと、", "そうだなあ、", "うーん、"),  # ... a question
    "sorry": ("あー、そっか、", "そっかあ、", "あらら、"),  # ... something that went badly
    "glad": ("へえ、いいね、", "おお、いいね、", "わあ、"),  # ... something that went well
    "agree": ("うん、", "そうだね、", "うんうん、"),  # ... an opinion, or a feeling to share
    "ok": ("うん、", "はーい、", "おっけー、"),  # ... something asked for
    "ack": ("へえ、", "そうなんだ、"),  # ... anything else: news
    "any": ("あー、", "んー、", "うん、"),  # ... or picked blind: a sound that anything can follow
}
_CORRECTS = re.compile(r"^(?:いや|いえ|いいえ|ううん|違|ちが|そうじゃな|そうではな|じゃなくて|でも|だから|だって)")
_REQUEST = re.compile(
    r"(?:て|で)(?:よ|ね|くれ(?:る|ない|ます|ません)?(?:か|かな)?|ください|下さい|ほしい(?:な|んだけど)?|欲しい(?:な|んだけど)?|もらえ(?:る|ます|ない|ません)(?:か|かな)?|みて)?$|お願い(?:します)?$|ちょうだい$|頼む$"
)
_RELIEF = re.compile(r"よかった|良かった|助かった|ほっとした")
_CASUAL = re.compile(r"(?:知ってる|わかる|分かる|覚えてる|聞いてる|聞こえる|聞こえてる|言ってる|見える|いる|ある)(?:の|かな)?[?？]?$")
_SHARED = re.compile(r"(?:よね|だよな|よな|でしょ|だろ|じゃない|じゃん|と思う(?:んだ)?(?:よ|けど)?|気がする|ね)$")
_GREETING = re.compile(
    r"^(?:こんにち[はわ]|こんばん[はわ]|おはよう?|やっほー?|もしもし|ただいま|おやすみ|ありがとう?|はじめまして|どうも|ねえ|ハロー|hello|hi)", re.IGNORECASE
)
_WH = re.compile(r"なに|何|どこ|いつ|誰|だれ|どう|どれ|どの|どんな|どっち|なんで|なぜ|いくつ|いくら|だっけ|かな")
_BAD = re.compile(
    r"(?:つら|辛|疲れ|忙し|しんど|大変|面白くな|おもしろくな|つまらな|残念|最悪|痛|だめ|ダメ|困|嫌|悲し|寂し|さみし|眠|休めな|休めて(?:い)?な|できな|失敗|怒られ|寒|暑|落ち込|不安|心配|落とし|なくし|無くし|壊|忘れ|遅刻|風邪|熱が|負け|怪我|けが|振られ|フラれ)"
    + r"(?!.{0,4}(?:なく|ない|なかっ|ません))"
)
_GOOD = re.compile(
    r"(?:楽し|嬉し|うれし|かわい|可愛|おいし|美味|よかった|良かった|最高|すご|面白かった|おもしろかった|好き|できた|受かっ|勝っ|もらっ|買っ)"
    + r"(?!.{0,4}(?:なく|ない|なかっ|ません))"
)


@dataclass
class Options:
    speaker: int = 3  # ずんだもん
    persona: str = ""  # who the voice is when the page leaves it empty
    closed_ms: int = 350  # quiet that ends a turn when the utterance reads as finished
    open_ms: int = 1100  # ... when it reads as unfinished
    commit_ms: int = 600  # ... when it cannot be told
    hold_seconds: float = 0.6  # voice over a reply that pauses it
    filler_ms: int = 500  # after the turn ends, quiet before a filler is said (0: never)
    history: int = 40
    fast_sentences: int = 2  # a reply is cut after this many sentences, whatever the model wrote
    deep_sentences: int = 3
    # The first word of a reply: "any" is a prepared sound that says nothing, picked at random,
    # after which the model reacts in its own words; "clip" picks a prepared sound from what the user said,
    # "model" has the fast model write one while the user speaks, "off" has none.
    opener: str = "clip"
    # Who writes the reply: "haiku" (which hands a hard question to the deep model), or "opus": the fast
    # model says only a word that takes what was said, and the deep model, asked at the same time, the rest.
    body: str = "haiku"
    stream: bool = False  # a phrase is sent on while it is still being synthesized, where the voice can
    opener_more: int = 0  # "any": at most this many more sounds after the first, while the reply is not there
    opener_gap: float = 0.5  # ... with this much quiet between two of them
    opener_every: float = 1.0  # seconds between two looks at the utterance in progress
    verbose: bool = False
    record_dir: str | None = None  # the user's utterances are kept here, to compare recognizers


@dataclass
class Draft:
    """The answer to a guess of what the user said."""

    audio: np.ndarray
    task: asyncio.Task | None = None
    text: str = ""
    kind: str = "none"  # "none" | "backchannel" | "speech"
    dropped: bool = False
    failed: Exception | None = None  # the words were not made out: there is nothing to answer
    writing: bool = False  # the reply's own words have begun to arrive
    asr_seconds: float = 0.0
    last_voice: float = 0.0
    recognized: asyncio.Event = field(default_factory=asyncio.Event)
    committed: asyncio.Event = field(default_factory=asyncio.Event)
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)  # (text, pcm, model), then None
    messages: list[dict[str, str]] | None = None  # the conversation its answer is written to, once that is begun
    spoken: str = ""  # what of the reply before it had been heard by then

    def cancel(self) -> None:
        if self.task is not None:
            self.task.cancel()


@dataclass
class Opener:
    """The first word of a reply, made from the utterance while it was still going on."""

    utterance: int
    order: int
    basis: str  # what the user had said by then
    text: str
    pcm: np.ndarray


class Conversation:
    def __init__(self, ws, recognizer, tts, clips, options: Options):
        self.ws, self.tts, self.options = ws, tts, options
        self._recognizer = recognizer  # () -> a session of duplex_voice.recognizers
        self.recognizer: Any = None  # a session of duplex_voice.recognizers, from "start" on
        self._clips = clips  # async (speaker) -> {"filler": [(text, pcm)], "nod": [...]}
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self.started = False
        self.next_id = 0  # not begun again with a conversation: the page may still hold the last one's voice
        # What the conversation is, whoever talks (talk.py), while one goes on: here, the creature in the page's room,
        # which Haiku moves on what is said, and what happens to it.
        self.talk: Talk | None = None
        self._reset()

    def _reset(self) -> None:
        self.endpointer = Endpointer(commit_ms=self.options.commit_ms)
        self.history: list[dict[str, str]] = []
        self.draft: Draft | None = None
        self.committed: Draft | None = None  # the last one whose turn was taken as over
        self.reply_task: asyncio.Task | None = None
        self.units: dict[int, str] = {}  # the reply in progress: id -> text
        self.heard: list[int] = []  # ... those the user began to hear
        self.pending: set[int] = set()  # ... those sent and not yet played to the end
        self.paused = False
        self.last_voice = time.monotonic()
        self.nodded = False
        self.utterance = 0
        self.carry: np.ndarray | None = None  # the audio of a turn that turned out not to be over
        self.opener: Opener | None = None
        self.listener: asyncio.Task | None = None
        self.last_opener = ""

    # ---- to the browser

    async def _send(self, **message) -> None:
        async with self._lock:
            await self.ws.send_json(message)

    async def _tell(self, state: dict) -> None:
        await self._send(**state)

    async def _send_audio(self, text: str, pcm: np.ndarray, model: str = "", aside: bool = False) -> int:
        self.next_id += 1
        head = json.dumps({"id": self.next_id, "text": text, "model": model, "aside": aside}).encode()
        body = (np.clip(pcm, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        if not aside:
            self.units[self.next_id] = text
            self.pending.add(self.next_id)
        async with self._lock:
            await self.ws.send_bytes(struct.pack("<I", len(head)) + head + body)
        return self.next_id

    def _spawn(self, coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # ---- from the browser

    async def run(self) -> None:
        try:
            async for message in self.ws:
                if message.type.name == "BINARY":
                    if self.started:
                        await self._microphone(np.frombuffer(message.data, dtype="<i2").astype(np.float32) / 32768.0)
                elif message.type.name == "TEXT":
                    await self._control(json.loads(message.data))
        finally:
            await self._stop()

    async def _stop(self) -> None:
        """The conversation's work is over before this returns: nothing of it is left to write to the page or to the recognizer."""
        self.started = False
        working = list(self._tasks)
        for task in working:
            task.cancel()
        if working:
            await asyncio.wait(working)
        if self.recognizer is not None:
            await self.recognizer.close()
            self.recognizer = None
        if self.talk is not None:
            talk, self.talk = self.talk, None
            await talk.close()

    async def _hush(self) -> None:
        """The conversation is put aside while the page stays: what it still holds of the reply is not played."""
        speaking = self.replying
        await self._stop()
        self.units, self.heard, self.pending, self.paused = {}, [], set(), False
        if speaking:
            await self._send(type="clear")

    async def _control(self, message: dict) -> None:
        kind = message.get("type")
        if kind == "start":
            await self._hush()
            self._reset()
            try:
                self.speaker = int(message.get("speaker", self.options.speaker))
                self.clips = await self._clips(self.speaker)
            except (TypeError, ValueError) as error:  # not a voice there is: nothing to stay for
                await self._send(type="error", message=f"その声では始められません: {error}")
                await self.ws.close()
                return
            self.recognizer = self._recognizer()
            self.recognizer.on_lost = lambda why: self._spawn(self._send(type="error", message=f"聞き取りが切れました。つなぎ直しています（{why}）"))
            self.backchannel = bool(message.get("backchannel", True))
            self.base = llm.base_prompt(str(message.get("persona", "")).strip() or self.options.persona) + character.BODY
            self.started = True
            await self._send(type="state", state="idle")
            # The creature: put where a conversation finds it, and left to its own life, which goes on while it talks.
            self.talk = Talk(self._tell)
            await self._tell(self.talk.body.state())
            await self.talk.start()
        elif kind == "stop":
            await self._hush()
            await self._send(type="state", state="idle")
        elif kind == "played":
            unit = int(message["id"])
            if unit in self.units and unit not in self.heard:
                self.heard.append(unit)
                if self.talk and self.units[unit]:  # (a phrase that comes in pieces has its words with the first)
                    self.talk.saying(self.units[unit])  # as it begins to be heard
            if message.get("done"):
                self.pending.discard(unit)

    @property
    def replying(self) -> bool:
        """A reply is being made or is still being played."""
        return bool(self.pending) or (self.reply_task is not None and not self.reply_task.done())

    async def _microphone(self, pcm: np.ndarray) -> None:
        self.recognizer.feed(pcm)
        for event, audio in self.endpointer.feed(pcm):
            if event == "start":
                self.nodded = False
                # The turn was taken as over, but its words are not known yet and the voice
                # is back: it was a pause, and this is the same utterance going on.
                unheard = self.committed if self.committed is not None and not self.committed.recognized.is_set() else None
                late = unheard is not None
                self.carry = unheard.audio if unheard else None
                if unheard:
                    unheard.dropped = True
                    unheard.cancel()
                    unheard.recognized.set()
                self.recognizer.begin(keep=late)
                if not late:
                    self.utterance += 1
                    self.opener = None
                if self.options.opener == "model" and not self.replying and (self.listener is None or self.listener.done()):
                    self.listener = self._spawn(self._listen(self.utterance))
                await self._send(type="state", state="hearing")
            elif event == "pause" and audio is not None:
                self._drop_draft()
                self.draft = self._draft(audio)
            elif event == "resume":
                self._drop_draft()
            elif event == "end":
                if self.listener is not None:
                    self.listener.cancel()
                draft, self.draft = self.draft, None
                if audio is None:  # a click, a cough
                    if draft is not None:
                        draft.cancel()
                    await self._resume()
                    await self._send(type="state", state="idle")
                    continue
                if draft is None:
                    draft = self._draft(audio)
                draft.last_voice = self.last_voice
                draft.committed.set()
                self.committed = draft
                self._spawn(self._deliver(draft))
        if self.endpointer.speaking:
            self.last_voice = time.monotonic() - self.endpointer.quiet_seconds
            # A word over the reply is let through; a sentence over it makes the reply wait.
            if self.replying and not self.paused and self.endpointer.voiced_seconds >= self.options.hold_seconds:
                self.paused = True
                await self._send(type="pause")

    async def _resume(self) -> None:
        if self.paused:
            self.paused = False
            await self._send(type="resume")

    # ---- drafts

    def _drop_draft(self) -> None:
        if self.draft is not None:
            self.draft.cancel()
            self.draft = None

    def _draft(self, audio: np.ndarray) -> Draft:
        if self.carry is not None:
            audio = np.concatenate([self.carry, audio])
        draft = Draft(audio)
        draft.task = self._spawn(self._write(draft))
        return draft

    def _messages(self, text: str) -> list[dict[str, str]]:
        """The conversation as the user heard it, plus what they just said."""
        turns = list(self.history[-self.options.history :])
        spoken = "".join(self.units[unit] for unit in self.heard)
        if spoken:
            turns.append({"role": "assistant", "content": spoken})
        # With where its body is now, and what it is doing: it is asked about that, and its body moves by itself too.
        turns.append(
            {"role": "user", "content": text + (f"\n<system-reminder>あなたの体のいま：{self.talk.body.now()}</system-reminder>" if self.talk else "")}
        )
        merged: list[dict[str, str]] = []
        for turn in turns:  # an interrupted reply nobody heard leaves two user turns in a row
            if merged and merged[-1]["role"] == turn["role"]:
                merged[-1] = {"role": turn["role"], "content": merged[-1]["content"] + "\n" + turn["content"]}
            else:
                merged.append(dict(turn))
        return merged

    async def _listen(self, utterance: int) -> None:
        """While the user speaks: every now and then, read what was said so far and prepare an opener for it."""
        order, last = 0, ""
        await asyncio.sleep(0.8)
        while self.endpointer.speaking and self.utterance == utterance:
            began = time.monotonic()
            if self.endpointer.quiet_seconds < 0.1:  # in a pause the draft does the reading
                text = (await self.recognizer.partial(self.endpointer.snapshot()))["text"]
                if text != last and re.search(r"\w", text) and not any(noise in text for noise in NOISE):
                    order, last = order + 1, text
                    self._spawn(self._open(utterance, order, text))
            await asyncio.sleep(max(0.05, self.options.opener_every - (time.monotonic() - began)))

    async def _open(self, utterance: int, order: int, basis: str) -> None:
        try:
            began = time.monotonic()
            text = await llm.opener(self.base, self._messages(basis))
            asked = time.monotonic() - began
            if not text:
                self._log(f"opener {order}: none ({asked:.2f} s) for {basis!r}")
                return
            pcm = await self.tts.synthesize(text, self.speaker)
            self._log(f"opener {order}: {text!r} (model {asked:.2f} s, in all {time.monotonic() - began:.2f} s) for {basis!r}")
        except Exception:  # noqa: BLE001 - an opener is a nicety
            return
        current = self.opener
        if self.utterance == utterance and (current is None or current.order < order):
            self.opener = Opener(utterance, order, basis, text, pcm)

    def _log(self, text: str) -> None:
        if self.options.verbose:
            print(f"{time.monotonic() - self.last_voice:+6.2f}  {text}", flush=True)

    def _opener_for(self, text: str) -> Opener | None:
        """The opener to begin the reply to ``text`` with, if one was made from enough of it."""
        opener = self.opener
        if opener is None or opener.utterance != self.utterance or len(opener.basis) < 0.4 * len(text):
            return None
        # Half a question reads as a statement, and "I see," is no way to begin an answer.
        # A sound of thinking begins any answer.
        if _asks(opener.basis) != _asks(text) and not (_asks(text) and _THINKING.match(opener.text)):
            return None
        return opener

    async def _write(self, draft: Draft) -> None:
        options = self.options
        try:
            if not draft.recognized.is_set():  # (set already: recognized before, and written again, see _again)
                result = await self.recognizer.recognize(draft.audio)
                draft.text, draft.asr_seconds = result["text"], result["seconds"]
                if not re.search(r"\w", draft.text) or any(noise in draft.text for noise in NOISE):
                    draft.kind = "none"
                elif self.replying and BACKCHANNEL.match(draft.text):
                    draft.kind = "backchannel"
                else:
                    draft.kind = "speech"
                state = turn_state(draft.text) if draft.kind == "speech" else "closed"
                if self.draft is draft and not draft.committed.is_set():
                    self.endpointer.commit_ms = {"closed": options.closed_ms, "open": options.open_ms}.get(state, options.commit_ms)
                if draft.kind == "speech":
                    # The conversation its answer is written to, and what of the reply before it the person had heard
                    # by now (see _deliver). Taken before anyone is told the words are made out: the turn's own words
                    # are put into the history then, and would be in it twice.
                    draft.spoken, draft.messages = "".join(self.units[unit] for unit in self.heard), self._messages(draft.text)
                draft.recognized.set()
                if draft.kind != "speech":
                    return
                await self._send(type="user", text=draft.text, final=False)
                if self.talk:
                    self.talk.body.heard()  # a guess still: kept once the turn is taken as over (_deliver)
                if (
                    state == "open"
                    and self.backchannel
                    and not self.nodded
                    and not self.replying
                    and not draft.committed.is_set()
                    and len(draft.audio) > 1.5 * self.endpointer.sample_rate
                ):
                    self.nodded = True  # "go on": once per utterance
                    await self._send_clip("nod")
            assert draft.messages is not None
            messages = draft.messages
            handoff: list[bool] = []
            said: list[str] = []
            begun, echoed = "", False
            if options.opener in ("clip", "any"):
                kind = opener_kind(draft.text) if options.opener == "clip" else None if _wordless(draft.text) else "any"
                if kind:
                    choices = [clip for clip in self.clips[kind] if clip[0] != self.last_opener] or self.clips[kind]
                    begun, pcm = random.choice(choices)
                    self.last_opener = begun
                    await draft.queue.put((begun, pcm, ""))
            elif options.opener == "model":
                opener = self._opener_for(draft.text)
                if opener:
                    begun = opener.text
                    await draft.queue.put((begun, opener.pcm, "haiku"))
            self._log(f"draft: {draft.text!r}, opener: {begun!r}")
            if options.opener in ("clip", "any"):
                print(f"opener {begun or '-':10} <- {draft.text}", flush=True)  # kept, to see where the pick is off
            if options.body == "opus" and not _wordless(draft.text):

                async def react() -> None:
                    word = await llm.reaction(self.base, messages, begun)
                    draft.writing = True
                    if word and _PUNCTUATION.sub("", word) != _PUNCTUATION.sub("", begun):
                        await self._voice(draft, word, "haiku")

                async def settle() -> None:
                    if not reacting.done():  # the answer is there first: it goes without the word
                        reacting.cancel()
                    await asyncio.wait([reacting])
                    draft.writing = True

                reacting, count = asyncio.create_task(react()), 0
                try:
                    async with self._desk(draft):
                        async for unit in phrases(llm.deep(self.base, messages, begun, reacted=True)):
                            await self._voice(draft, unit, "opus", settle)
                            await draft.committed.wait()
                            count += _ends_sentence(unit)
                            if count >= options.deep_sentences:
                                break
                finally:
                    reacting.cancel()
            else:

                async def reply():
                    async for delta in llm.fast(self.base, messages, begun, options.opener == "any"):
                        draft.writing = True
                        yield delta

                async for unit in phrases(llm.without_handoff(reply(), handoff)):
                    if begun and not said and not echoed and _PUNCTUATION.sub("", unit) == _PUNCTUATION.sub("", begun):
                        echoed = True  # asked for what follows the opener, the model at times writes the opener too
                        continue
                    if sum(map(_ends_sentence, said)) >= options.fast_sentences:
                        continue  # said enough; the rest is read only for the handoff mark at its end
                    await self._voice(draft, unit, "haiku")
                    said.append(unit)
                    await draft.committed.wait()  # one phrase is enough for a guess
            if handoff:
                await draft.committed.wait()
                count = 0
                async with self._desk(draft):
                    async for unit in phrases(llm.deep(self.base, messages, begun + "".join(said))):
                        await self._voice(draft, unit, "opus")
                        count += _ends_sentence(unit)
                        if count >= options.deep_sentences:
                            break
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - shown to the user
            if not draft.recognized.is_set():
                draft.failed = error
                draft.recognized.set()
            await draft.queue.put(error)
        finally:
            await draft.queue.put(None)

    @contextlib.asynccontextmanager
    async def _desk(self, draft: Draft) -> AsyncIterator[None]:
        """While the deep model writes the answer to ``draft``, the creature is at its desk: from when the turn is
        taken as over (until then the draft is a guess, and the question may never be asked)."""
        talk = self.talk

        async def sit() -> None:
            await draft.committed.wait()
            if talk:
                async with talk.asking():
                    await asyncio.Event().wait()  # until the answer is written, or given up

        sitting = asyncio.create_task(sit())
        try:
            yield
        finally:
            sitting.cancel()
            await asyncio.gather(sitting, return_exceptions=True)

    async def _voice(self, draft: Draft, text: str, model: str, ready=None) -> None:
        """``text`` spoken into the draft's queue: whole, or with ``stream`` piece by piece as it is made.

        ``ready`` is awaited when the first of it is there, before it is queued.
        """
        first = True
        if self.options.stream:
            async for pcm in self.tts.stream(text, self.speaker):
                if first and ready:
                    await ready()
                await draft.queue.put((text if first else "", pcm, model))
                first = False
        else:
            pcm = await self.tts.synthesize(text, self.speaker)
            if ready:
                await ready()
            await draft.queue.put((text, pcm, model))

    async def _again(self, stale: Draft) -> Draft:
        """A draft in the place of ``stale``, with the same words, its answer written to the conversation as it stands now."""
        print(f"  (more of the last reply was heard than its answer knew of: written again) {stale.text}", flush=True)
        stale.cancel()
        if stale.task is not None:
            await asyncio.wait([stale.task])
        draft = Draft(stale.audio, text=stale.text, kind=stale.kind, asr_seconds=stale.asr_seconds, last_voice=stale.last_voice)
        draft.recognized.set()
        draft.committed.set()
        draft.messages = self._messages(draft.text)
        if self.committed is stale:
            self.committed = draft
        draft.task = self._spawn(self._write(draft))
        return draft

    async def _send_clip(self, kind: str) -> None:
        text, pcm = random.choice(self.clips[kind])
        await self._send_audio(text, pcm, aside=True)

    # ---- replies

    async def _deliver(self, draft: Draft) -> None:
        try:
            await draft.recognized.wait()
            if draft.dropped:
                return
            if draft.failed is not None:
                print(f"  not heard: {type(draft.failed).__name__}: {draft.failed}", flush=True)
                await self._resume()
                await self._send(type="user", text="", final=True)
                await self._send(type="error", message=f"{type(draft.failed).__name__}: {draft.failed}")
                await self._send(type="state", state="idle")
                return
            if draft.kind != "speech":
                print(f"  not a turn ({draft.kind}): {draft.text}", flush=True)
                await self._resume()
                await self._send(type="user", text="", final=True)
                await self._send(type="state", state="idle")
                return
            previous, self.reply_task = self.reply_task, asyncio.current_task()
            if previous is not None and not previous.done():
                print(f"  reply cut short by: {draft.text}", flush=True)
                previous.cancel()
                await asyncio.wait([previous])  # its end is waited for; this one's own is not taken for it
            interrupted = bool(self.pending) or self.paused
            spoken = "".join(self.units[unit] for unit in self.heard)
            if spoken:
                self.history.append({"role": "assistant", "content": spoken})
            self.units, self.heard, self.pending, self.paused = {}, [], set(), False
            if draft.messages is not None and draft.spoken != spoken:
                # The answer was begun while the reply before it was still being played, and more of that was heard
                # in the end than the model was told: the person may be speaking of just that. Written again.
                draft = await self._again(draft)
            if interrupted:
                await self._send(type="clear")
            self.history.append({"role": "user", "content": draft.text})
            if self.options.record_dir:
                self._spawn(self._keep(self.options.record_dir, draft))
            await self._send(type="user", text=draft.text, final=True)
            if self.talk:
                self.talk.heard(draft.text)
            await self._send(type="assistant_start")
            await self._send(type="state", state="thinking")
            first, filler = True, 0 if self.options.opener in ("clip", "any") else self.options.filler_ms / 1000
            more, again = 0, 0.0  # "any": sounds like the opener go on until the reply's words are on their way
            while True:
                if more:
                    try:
                        item = await asyncio.wait_for(draft.queue.get(), again)
                    except TimeoutError:
                        if draft.writing:
                            more = 0
                            continue
                        more -= 1
                        text, pcm = random.choice(self.clips["any"])
                        again = len(pcm) / SAMPLE_RATE + self.options.opener_gap
                        await self._send_audio(text, pcm, model="")
                        continue
                elif first and filler:
                    try:
                        item = await asyncio.wait_for(draft.queue.get(), filler)
                    except TimeoutError:
                        filler = 0
                        await self._send_clip("filler")
                        continue
                else:
                    item = await draft.queue.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    print(f"  reply failed: {type(item).__name__}: {item}", flush=True)
                    await self._send(type="error", message=f"{type(item).__name__}: {item}")
                    break
                text, pcm, model = item
                if first:
                    first = False
                    await self._send(
                        type="timing",
                        wait=round(time.monotonic() - draft.last_voice, 2),
                        asr=round(draft.asr_seconds, 2),
                        model=model or "clip",
                    )
                await self._send_audio(text, pcm, model=model)
                if text:
                    print(f"  {time.monotonic() - draft.last_voice:5.2f} s  [{model or 'clip'}] {text}", flush=True)
                if self.options.opener == "any" and model == "":
                    more, again = self.options.opener_more, len(pcm) / SAMPLE_RATE + self.options.opener_gap
                else:
                    more = 0
            # All of the reply has been sent, be it nothing: the page, which goes by this and not by its player
            # having run dry (as it does between two phrases, or after a filler), is not left waiting.
            await self._send(type="assistant_end")
        except ConnectionResetError:
            pass
        finally:
            draft.cancel()

    async def _keep(self, directory: str, draft: Draft) -> None:
        try:
            await asyncio.to_thread(_record, directory, draft.audio, self.endpointer.sample_rate, draft.text)
        except OSError as error:
            print(f"  (not recorded: {error})", flush=True)


def _record(directory: str, audio: np.ndarray, rate: int, text: str) -> None:
    from pathlib import Path

    import soundfile as sf

    folder = Path(directory).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    sf.write(folder / f"{name}.wav", audio, rate, subtype="PCM_16")
    (folder / f"{name}.txt").write_text(text + "\n", encoding="utf-8")


_THINKING = re.compile(r"(?:えー*っ?と|そう(?:だ|です)(?:な|ね)[あぁー]*|う[ーう]*ん(?:と)?)(?:ね)?[、。]?$")


def _wordless(text: str) -> bool:
    """A greeting, or a word or two: the reply begins at once."""
    body = _PUNCTUATION.sub("", text)
    return len(body) < 7 or bool(_GREETING.match(body))


def opener_kind(text: str) -> str | None:
    """Which of ``CLIPS`` begins the reply to ``text``; None: it begins without one.

    Only the words of the utterance are looked at, so a kind is given where they are
    plain about it and the least committal one, or none, elsewhere.
    """
    body = _PUNCTUATION.sub("", text)
    if len(body) < 7 or _GREETING.match(body) or _CORRECTS.match(body):
        return None  # a greeting, a word or two, "no, I meant ..."
    if re.search(r"じゃないよ|じゃなくて|ではなくて|[をがはにでともへ]$", body):
        return None  # a correction, or cut off in the middle
    if _WH.search(body) and re.search(r"(?:と思う|だろう|でしょう|かな)$", body):
        return "think"  # "how do you think ..."
    if re.search(r"教えて(?:よ|ね|ください|くれ(?:る|ない)?|ほしい(?:な)?)?$", body):
        return "think"  # asked for, but it is an answer that is wanted
    if _REQUEST.search(body) and not re.search(r"[てで][?？][。\s]*$", text):  # "...だって?" asks
        return "ok"
    if _asks(text):
        return None if _CASUAL.search(body) else "think"  # "you know ...?" is answered at once
    if _RELIEF.search(body):
        return "glad"
    if _BAD.search(body):
        return "sorry"
    if _GOOD.search(body):
        return "glad"
    return "agree" if _SHARED.search(body) else "ack"


_PUNCTUATION = re.compile(r"[、。！？!?\s]")


def _asks(text: str) -> bool:
    return bool(re.search(r"(?:[?？]|か|かな|教えて(?:ください)?|ある|なに|何)[。、\s]*$", text))


def _ends_sentence(unit: str) -> bool:
    return bool(re.search(r"[。！？!?]$", unit))


async def make_clips(tts, speaker: int) -> dict[str, list[tuple[str, np.ndarray]]]:
    """The short sounds that fill a wait, synthesized ahead."""
    texts = [text for kind in CLIPS.values() for text in kind]
    audio = dict(zip(texts, await asyncio.gather(*(tts.synthesize(text, speaker) for text in texts)), strict=True))
    return {kind: [(text, audio[text]) for text in members] for kind, members in CLIPS.items()}
