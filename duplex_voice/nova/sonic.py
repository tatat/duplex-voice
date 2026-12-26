"""Nova Sonic as what talks in a conversation (speaker.py): its streams, one after another, and what is done here
because the model cannot do it as it is asked.

- It is told the conversation so far only when a stream begins, and a stream lasts eight minutes: before that, and
  whenever who it is changes, the conversation moves to a new one (``switch``).
- A tool's result can be given only once, whole, and only to the stream that asked: the expert's answer is waited
  for to its end, and one whose stream is gone meanwhile is brought to the next by putting the question again (``bring``).
- Nothing can be written into a conversation without its answering aloud: what it is to be told (``tell``) waits
  for the next thing it asks for, and goes with that result.
- It says it is asking the expert and calls nothing, now and then: Haiku reads over its shoulder (``oversee``).
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any

from .. import character, transcript, voice, writer
from ..speaker import Listener, Unsupported
from . import prompts, wire
from .watcher import joined, unasked

DATA = re.compile(r"\s*[\[{]\s*[\[{\"]")  # the beginning of JSON, which nobody says

RENEW = 6.5 * 60  # seconds after which a stream is replaced: the model ends one at 8 minutes
NOTES = 20  # things for the model to know that are kept until it asks for something
CARRIED = 20.0  # seconds an answer brought to a new stream waits for that stream to ask for it
QUIET = 4.0  # seconds nobody has said anything, before it is told of something that happens (happened)
APART = float(os.environ.get("DUPLEX_SONIC_NOTICE_APART", "60"))  # seconds between two things it is so told of
PATIENCE = 10.0  # seconds what is written to it waits for whoever is speaking to finish, or for a stream to write it to
ECHO = 5.0  # seconds after something is written to it in which its own report of it, if it makes one, would come
LATE = 1.0  # seconds after an utterance is taken to be over in which what the model heard of it may still be written


class Sonic:
    """The streams of one conversation with the model, and what goes on on the one that is the conversation's now."""

    @property
    def turns(self) -> list[dict]:
        return self.talk.turns

    def __init__(self, on: Listener, args) -> None:
        self.on, self.args = on, args
        self.talk, self.log = on.talk, on.talk.log
        self.told = on.told
        self.hearing = False
        self.opus: Any = False  # an answer of the expert's given to the model and not yet said: {question, answer, after}
        self.muted = False  # what it is saying is not to be heard (a tool's result it has made up)
        self.asks = 0  # the questions it has put to the expert
        self.notes: list[tuple[int, str]] = []  # what it is to be told (tell), numbered, until it next asks for something
        self.noted = 0  # how many it has been told in all
        self.noticed = 0.0  # when it was last told of something as it happened (happened)
        self.giving = asyncio.Lock()
        self.said = 0  # the things it has said
        self.unit: object = None  # the voice of the one it is saying now
        self.own_voice = True  # its voice is played (False: another voice reads what it writes)
        self.recent: deque[bytes] = deque(maxlen=150)  # the microphone's last 3 s, as the model heard them
        self.facing_whom: Any = None
        self.carried: dict | None = None  # an answer of the expert's whose stream is gone, for the next to ask (bring)
        self.watching: dict[str, Any] = {"busy": False, "again": False, "turn": 0, "told": (0, 0)}
        self.wrote: list[tuple[float, str]] = []  # what was put to it again as if said, and until when its echo may come
        # One stream is put in another's place at a time: two at once would each let go of the same old one, and
        # the first of the new ones would be left open with nobody hearing it.
        self.replacing = asyncio.Lock()
        self.current: wire.Link  # the stream the conversation is on, from open() on
        self.pumps: dict[int, asyncio.Future] = {}  # what hears each stream out, by the stream's id
        self.ended: list[asyncio.Future] = [asyncio.get_running_loop().create_future()]  # resolves when the current stream ends by itself
        self.began = 0.0  # when the first stream was open
        self.tasks: list[asyncio.Future] = []
        self.keeping: asyncio.Future[BaseException] | None = None

    @property
    def busy(self) -> bool:
        return bool(self.opus)

    async def open(self) -> None:
        """The first stream, told the conversation so far; and from here on it is kept going."""
        if self.on.brief().direct is not None:
            raise Unsupported("Nova Sonic はページと直接には音声をやりとりできない")
        self.current = await self.connect(*self.told())
        self.talk.renewed(self.current.knew)  # (it may be told a conversation to begin from)
        self.began = time.monotonic()
        self.pumps[id(self.current)] = asyncio.ensure_future(self.pump(self.current))
        self.keeping = asyncio.ensure_future(self._keep())
        self.tasks = [asyncio.ensure_future(self._renewing()), self.keeping]

    async def failed(self) -> BaseException:
        assert self.keeping
        return await self.keeping

    async def _keep(self) -> BaseException:
        """A stream that ends under the conversation (its time was up, or it broke) is followed by another, once:
        returns when that cannot be, with why."""
        recovered = 0.0
        while True:
            reason = await self.ended[0]
            self.ended[0] = asyncio.get_running_loop().create_future()
            if time.monotonic() - recovered < 30:
                return reason or RuntimeError("the stream keeps ending")
            recovered = time.monotonic()
            print(f"sonic stream ended by itself ({why(reason)}): starting another", flush=True)
            self.on.tell("The stream was lost: connecting again", "renew")
            try:
                await self.switch()
            except Exception as error:  # noqa: BLE001
                return error

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        last = self.current
        self.current = None  # type: ignore[assignment]  # over: no stream is the conversation's any more
        await self.retire(last)
        for pump in self.pumps.values():
            pump.cancel()

    def facing(self, who: Any) -> None:
        """The microphone it is given from now on is ``who``'s."""
        if self.facing_whom is not who:
            self.recent.clear()  # the last one's words: not the beginning of this one's, should a new stream be played it
        self.facing_whom = who
        if self.current:
            self.current.whose = who

    async def hear(self, pcm: bytes | None) -> None:
        """A frame of the microphone it is given; None: nobody's, and the stream is kept going with quiet."""
        if pcm is None:
            await self.feed(wire.SILENCE)
        else:
            self.recent.append(pcm)
            await self.feed(wire.audio(pcm))

    def played(self, unit: object, done: bool) -> None:
        """Nothing of its is timed by what the pages have played."""

    async def tell(self, text: str) -> None:
        """Something for it to know. Written into the conversation, it would be answered aloud: it is told with the
        result of the next thing it asks for."""
        print(f"  (for the voice to know, with the next thing it asks for: {text})", flush=True)
        self.noted += 1
        self.notes.append((self.noted, text))
        if len(self.notes) > NOTES:
            print(f"  (never told, more having come since: {self.notes[0][1]})", flush=True)
            del self.notes[0]

    async def write(self, link: wire.Link, name: str, words: str) -> None:
        """Words put to it in writing, as if said now, which it answers."""
        link.fresh = False
        self.on.unasked(False)  # it is put something: what it says next is an answer
        await link.send(*wire.text(f"{name}-{uuid.uuid4().hex[:8]}", "USER", words, interactive=True))

    async def again(self, link: wire.Link, words: str) -> None:
        """What a user has said already, put to it once more: should it report that as heard, nobody said it (``echoed``)."""
        now = time.monotonic()
        self.wrote = [*(one for one in self.wrote if one[0] > now), (now + ECHO, transcript.plain(words))]
        await self.write(link, "again", words)

    def echoed(self, text: str) -> bool:
        """Whether what it says it heard is what was put to it again (``again``), and not what anyone said."""
        now, plain = time.monotonic(), transcript.plain(text)
        self.wrote = [one for one in self.wrote if one[0] > now]
        found = next((one for one in self.wrote if one[1] == plain), None)
        if found:
            self.wrote.remove(found)
        return found is not None

    async def typed(self, text: str, who: Any) -> None:
        """Written to it as if said now. Not while someone is speaking (the two would be mixed), nor while one stream
        is being put in another's place: the one there is then is written to, whether or not it was told this with
        the conversation so far."""
        words = f"{who.name}：{text}" if self.on.brief().many else text
        patience = time.monotonic() + PATIENCE
        while True:
            while time.monotonic() < patience and (self.hearing or self.current.gone):
                await asyncio.sleep(0.05)
            async with self.replacing:
                link = self.current
                # (Someone may have begun to speak while the lock was waited for.)
                if not link.gone and (not self.hearing or time.monotonic() > patience):
                    try:
                        return await self.write(link, "typed", words)
                    except Exception as error:  # noqa: BLE001 - that stream is over: the next is written to
                        print(f"  (what was typed could not be given to the stream: {error})", flush=True)
                        self.over_for(link, error)
            if time.monotonic() > patience:
                raise RuntimeError("no stream to write to")

    async def happened(self, text: str) -> None:
        """Written to it as if said now, which it answers aloud: marked as a note, it says a word of its own about
        what the note tells (not the note, nor an answer to it), and knows it from then on.

        Only in a quiet moment, for it takes anything written to it while it speaks as being cut in on; and not
        again for a while, or it would be talking to itself all the time. What it is written is not this one thing
        but all that has happened to its body since it was last told, and how things are now (as a tool's result
        tells it: Talk.seen): what was not the moment to speak of, it comes to know with the next that is."""
        now, link = time.monotonic(), self.current
        if (
            link is None
            or link.gone
            or link.fresh  # told the conversation so far, and not yet spoken to: it would answer that
            or self.log.last_user() is None  # nobody has said anything yet
            or self.hearing
            or self.talk.waiting
            or self.opus  # an answer of the expert's it has yet to say
            or self.carried
            or not self.on.attending
            or self.on.playing(QUIET)
            or now - self.talk.body.talked() < QUIET
            or now - self.noticed < APART
        ):
            return
        last, self.noticed = self.noticed, now
        situation = self.talk.seen(told=False)["situation"]
        self.on.unasked()  # before it is written: its word may come at once
        try:
            await link.send(*wire.text("noticed-" + uuid.uuid4().hex[:8], "USER", f"<system-reminder>{situation}</system-reminder>", interactive=True))
        except Exception as error:  # noqa: BLE001 - that stream is over: it was not told
            self.noticed = last
            self.on.unasked(False)
            print(f"  (not told what happened, its stream being over ({error}): {text})", flush=True)
            return
        if link is self.current:  # (another stream since: that one knows nothing of it)
            self.talk.told = max(self.talk.told, now)
        print("  [noticed] " + situation.replace("\n", " / "), flush=True)
        self.on.tell(f"Nova Sonic was told: {text}")

    async def give(self, link: wire.Link, use: str, result: dict) -> None:
        """A tool's result, to the stream that asked; and with it what the model is to know (tell), which is told
        once: kept if the result could not be given."""
        async with self.giving:  # one at a time: two results being given at once would both carry the same notes
            notes = list(self.notes)
            if notes:
                result = {**result, "notices": "\n".join(text for _, text in notes)}
            await link.send(*wire.tool_result(use, result, "tool-" + uuid.uuid4().hex[:8]))
            if notes:
                self.notes = [note for note in self.notes if note[0] > notes[-1][0]]

    async def renew(self) -> None:
        """Who it is has changed: the instructions and the tools are a stream's from its beginning."""
        await self.switch()

    async def spare(self) -> None:
        """In a pause, a stream that knows the talk so far is got ready, where the current one does not."""
        if self.current.told != self.told()[0]:
            await self.switch(calm=True, spare=True)

    def still(self) -> None:
        """Whatever it says from here on goes unsaid, until it is spoken to again."""
        self.current.fresh = True

    async def connect(self, history: list[dict], summary: str) -> wire.Link:
        """A stream to the model, told who it is and what has been said so far, and listening."""
        # The history is as it was read just now: what happens while the stream opens is not in it. (Told none, it
        # knows of nothing that has happened: nobody has said anything yet.)
        knew = time.monotonic() if history else 0.0
        link = await wire.open(self.args.aws_region, self.args.aws_profile, told=history)
        link.knew = knew
        brief = self.on.brief()  # as things stand once it is open: who is in the room may have changed meanwhile
        self.own_voice = brief.own_voice
        past: list[dict] = []

        def answered(index: int) -> bool:
            """Whether the expert's answer was told in what the voice said after this turn of the user's: in any of
            the turns up to the next thing a user said (they are several where something was written in the chat
            or attached in between)."""
            for turn in history[index + 1 :]:
                if turn["role"] == "user":
                    break
                if turn.get("asked"):
                    return True
            return False

        # The API's own history has two voices and nothing else: told that way alone, a new stream sees questions
        # answered offhand, and takes to answering offhand. So what else happened is noted with the user's words.
        for index, turn in enumerate(history):
            said = turn["text"]
            if turn.get("before"):
                said = f"<system-reminder>What happened in the room before this: {'; '.join(turn['before'])}.</system-reminder>\n{said}"
            if turn["role"] == "user" and answered(index):
                said += "\n<system-reminder>ask_expert was called for this, and the answer it brought was said.</system-reminder>"
            if turn["role"] == "user" and turn.get("built"):
                # The same of what was asked of whoever writes the page: told the words alone, a new stream takes
                # saying that it has asked to be the asking.
                said += f"\n<system-reminder>{voice.ASK_BUILDER} was called for this.</system-reminder>"
            if turn["role"] == "user" and (events := transcript.after(history, index)):
                # Put with the user's words, as the note above is: a note in its own would be its to say again.
                said += f"\n<system-reminder>What happened in the room after this: {'; '.join(events)}.</system-reminder>"
            past += wire.text(f"past-{index}", "USER" if turn["role"] == "user" else "ASSISTANT", said)
        tools = [
            wire.tool(
                prompts.TOOL,
                "知識、計算、調べもの、考える必要のある質問を、裏の係に聞く。",
                {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
            )
        ]
        if brief.meeting:
            tools.append(
                wire.tool(
                    prompts.LEAVE,
                    "自分とのやりとりが終わったとき、または聞こえた発言が自分に向けたものでないときに、会話から下がって聞くだけに戻る。",
                    {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]},
                )
            )
        # Its body moves by itself too, whoever else moves it: it can find out where it is and what it has been doing.
        definition = self.talk.body.definition
        tools.append(wire.tool(character.NAME, character.description("自分の"), definition.schema()))
        tools.append(wire.tool(character.LOOK, character.LOOKING, {"type": "object", "properties": {}}))
        tools.append(
            wire.tool(voice.ASK_BUILDER, voice.ASKING_BUILDER, {"type": "object", "properties": {"request": {"type": "string"}}, "required": ["request"]})
        )
        await self._begin(
            link,
            {
                "sessionStart": {
                    "inferenceConfiguration": {"maxTokens": 1024, "topP": 0.9, "temperature": 0.7},
                    "turnDetectionConfiguration": {"endpointingSensitivity": "LOW"},
                }
            },
            {
                "promptStart": {
                    "promptName": wire.PROMPT,
                    "textOutputConfiguration": wire.PLAIN,
                    "audioOutputConfiguration": {**wire.AUDIO, "voiceId": brief.voice},
                    "toolUseOutputConfiguration": {"mediaType": "application/json"},
                    "toolConfiguration": {"tools": tools},
                }
            },
            *wire.text(
                "system",
                "SYSTEM",
                prompts.INSTRUCTIONS.format(persona=brief.persona, pace=voice.PACES[self.args.pace])
                + voice.chat(bool(self.on.talk.files))
                + voice.PAGES_TOOL
                + character.body_tool(definition)
                + character.LOOKS
                + (prompts.MEETING.format(name=brief.meeting) if brief.meeting else "")
                + (prompts.ROOM if brief.many else "")
                + (f"\n\nこの会話の、前のほうの覚え書き（ここより後のやりとりは続けて渡す）:\n{summary}" if summary else ""),
            ),
            *past,
            wire.microphone(),
        )
        return link

    async def _begin(self, link: wire.Link, *events: dict) -> None:
        """The first things said on a stream just opened; one that cannot be told them is closed, nobody else having it."""
        try:
            await link.send(*events)
        except BaseException:
            self.on.aside(link.close())
            raise

    def over_for(self, link: wire.Link, reason: Exception | None) -> None:
        """``link`` has ended: said once, and only if it is still the conversation's, so that another is begun."""
        if link is self.current and not link.gone and not self.ended[0].done():
            link.gone = True
            self.ended[0].set_result(reason)

    async def feed(self, *events: dict) -> None:
        """The microphone, to the stream that is the conversation's now.

        A stream that has just ended takes no more, and a frame finds that out before the stream's own end is heard:
        that is the stream's end, not the room's. The frames until another is begun are let go (the last second of
        them is kept, and told to the new one if it comes in the middle of a sentence)."""
        link = self.current
        if link.gone:
            return
        try:
            await link.send(*events)
        except Exception as error:  # noqa: BLE001 - whatever it was, this stream is over
            self.over_for(link, error)

    async def bring(self, given: dict) -> None:
        """An answer whose stream is gone is told by the stream there is now.

        Only the stream that asked can be given a tool's result. So the user's question is put to this one once more,
        in writing, as the user's (as ``oversee`` does): it asks the expert in the usual way, and is given the answer
        there already is, at once.
        """
        asked = next((turn for turn in self.turns if turn["role"] == "user" and turn["id"] == given["after"]), None)
        words = (asked["text"].strip() if asked else "") or given["question"]
        # Written to while it speaks, the voice takes itself to be cut in on; while it hears, the words would be mixed.
        patience = time.monotonic() + 20
        while time.monotonic() < patience and (self.hearing or self.on.playing(0.3)):
            await asyncio.sleep(0.1)
        link = self.current
        if not link or link.gone:
            print("  (no stream to bring the expert's answer to: not told)", flush=True)
            return
        self.carried = {**given, "until": time.monotonic() + CARRIED}
        print(f"  (put to the new stream again, to be given the answer there is: {words})", flush=True)
        try:
            await self.again(link, words)
        except Exception as error:  # noqa: BLE001 - that stream is over too
            self.carried = None
            print(f"  (the expert's answer could not be brought to the new stream: {error})", flush=True)

    async def oversee(self) -> None:
        """Haiku reads what the voice has just said, and what it should have asked the expert and did not is asked of it again.

        The voice now and then says it is asking and calls nothing, or lets a question go by that came just as
        an answer did. Its instructions forbid both, and it does both. So the question is put to it once more, in
        writing, as the user's: it then asks the expert in the usual way, and the answer comes back as any other.
        Once for a turn of the user's: if that does not make it ask, nothing will.
        """
        if self.watching["busy"]:
            self.watching["again"] = True  # what has been said meanwhile is read next
            return
        self.watching["busy"] = True
        try:
            while True:
                self.watching["again"] = False
                link, asks = self.current, self.asks
                last = self.log.last_user()
                if last and last["id"] != self.watching["turn"] and not self.talk.waiting and self.on.attending and not link.fresh:
                    began = time.monotonic()
                    # The last six, what the voice said one after another being one (and so counted after joining).
                    recent = joined(
                        [
                            {"role": t["role"], "text": transcript.spoken(t, self.on.brief().many), **({"asked": t["asked"]} if t.get("asked") else {})}
                            for t in self.turns[-18:]
                            if t["text"].strip() and not t.get("apart")
                        ]
                    )[-6:]
                    try:
                        kind, question = await unasked(recent)
                    except Exception as error:  # noqa: BLE001 - the conversation goes on unwatched
                        print(f"  (not watched: {error})", flush=True)
                        kind, question = "", ""
                    if kind == "B" and not (self.watching["told"][1] == last["id"] != self.watching["told"][0]):
                        # A question is let go by when the answer to an earlier one comes just as it is asked, and
                        # the voice tells that answer only. The fast model sees questions let go by in any talk
                        # (an answer of the voice's own, a question back), so it is believed of that moment only.
                        print(f"  (the watcher's B not taken up, no answer to an earlier question having just been told: {question})", flush=True)
                        kind, question = "", ""
                    if kind == "B":
                        # The user's own words again. Left to word the question, the fast model now and then
                        # words the one before it, which has been answered.
                        question = last["text"].strip() or question
                    # Written to while it speaks, the voice takes itself to be cut in on, and what it was saying is dropped.
                    patience = time.monotonic() + 20
                    while question and time.monotonic() < patience and self.on.playing(0.3):
                        await asyncio.sleep(0.1)
                    still = self.log.last_user()
                    if (
                        question
                        and link is self.current
                        and asks == self.asks
                        and not self.talk.waiting
                        and still is last
                        and self.watching["turn"] != last["id"]  # (not asked for a page meanwhile: tool_used)
                        and not self.hearing
                        and self.on.attending
                    ):
                        self.watching["turn"] = last["id"]
                        whom = "the page's writer" if kind == "C" else "the expert"
                        print(f"  {time.monotonic() - began:5.2f} s  [watch] not asked of {whom}, so put to the voice again: {question}", flush=True)
                        self.on.tell(f"Haiku: {whom} was not asked; putting it to the voice again: {question}")
                        await self.again(link, question)
                    elif question:
                        print(f"  (the watcher's question came too late to be put: {question})", flush=True)
                if not self.watching["again"]:
                    break
        finally:
            self.watching["busy"] = False

    def watch_said(self) -> None:
        if not self.on.unprompted:  # a word of its own about what happened is no answer to be looked into
            self.on.spawn(self.oversee())

    async def down(self, link: wire.Link) -> None:
        """What a stream sends, each kind of event to its own method below."""
        on = {
            "audioOutput": self.voiced,
            "userSpeechStart": self.speech_began,
            "userSpeechEnd": self.speech_ended,
            "contentStart": self.content_began,
            "textOutput": self.written,
            "toolUse": self.tool_used,
            "contentEnd": self.content_ended,
        }
        async for kind, body in link.events():
            if link is not self.current:
                continue  # let go: only heard out to its end
            if kind == "userSpeechStart":
                link.fresh = False
            elif link.fresh and kind in ("audioOutput", "toolUse", "textOutput"):
                # A new stream, told the conversation so far, tends to answer its last turn over again
                # (and to ask the expert again): until the user speaks, it has nothing to say.
                continue
            if kind in on:
                await on[kind](link, body)

    async def voiced(self, link: wire.Link, body: dict) -> None:
        """A piece of the model's voice, unless it is not to be heard."""
        if not self.muted and self.own_voice:
            await self.on.voice(base64.b64decode(body["content"]), self.unit)

    async def speech_began(self, link: wire.Link, body: dict) -> None:
        """The model takes someone to have begun speaking."""
        self.hearing = True
        # The utterance is theirs whose microphone the stream was being played, whoever has it when it is written;
        # and a tape is played to a stream before its owner is given the floor (see ``address``).
        link.speaker = link.whose or self.on.whose()
        self.on.speech(True)

    async def speech_ended(self, link: wire.Link, body: dict) -> None:
        """The model takes the utterance to be over: its answer is timed from here."""
        self.hearing = False
        link.ended = time.monotonic()
        self.on.speech(False, link.speaker)

    async def content_began(self, link: wire.Link, body: dict) -> None:
        """Whose words come next on this stream, and whether they are about to be said or have been."""
        link.role = body.get("role", "")
        link.stage = json.loads(body.get("additionalModelFields") or "{}").get("generationStage", "")
        if link.role == "ASSISTANT" and body.get("type") == "TEXT" and link.stage == "SPECULATIVE":
            self.muted = False  # a new thing to say: its text comes before its voice

    async def written(self, link: wire.Link, body: dict) -> None:
        """Text: what the model heard the user say, or what it is about to say itself."""
        text = body.get("content", "")
        if '"interrupted"' in text:
            await self.on.interrupted()
        elif link.role == "USER" and self.echoed(text):
            pass
        elif link.role == "USER":
            if link.whose is not link.speaker and not self.hearing and time.monotonic() - link.ended > LATE:
                # Not the last of an utterance over long ago: the first of one whose beginning went unannounced,
                # as that of a tape played all at once may.
                link.speaker = link.whose
            await self.on.heard(text, link.speaker)
        elif link.role == "ASSISTANT" and link.stage == "SPECULATIVE" and DATA.match(text):
            # Now and then the model, tired of waiting, makes up the tool's result and would read it out, brackets and all.
            self.muted = True
            print(f"  (not said: {text[:60]}…)", flush=True)
        elif link.role == "ASSISTANT" and link.stage == "SPECULATIVE":
            # What was asked of the expert for it, and answered; and which turn of the user's it was asked for, and
            # which is the last now that its answer is told.
            asked, self.opus = self.opus, False
            if asked:
                self.watching["told"] = (asked["after"], (self.log.last_user() or {"id": 0})["id"])
            self.said += 1
            self.unit = ("sonic", self.said)  # its voice comes after its words: what is given from here on is this one's
            await self.on.saying(text, {key: asked[key] for key in ("question", "answer")} if asked else None, self.unit)
            self.watch_said()

    async def tool_used(self, link: wire.Link, body: dict) -> None:
        """A tool called: one the conversation does at once (to move, to look, to step back), or (any other) to ask
        the expert, which takes its time beside the stream."""
        name = body.get("toolName")
        found = await self.on.called(name, body.get("content"))
        if name == voice.ASK_BUILDER and found and found.get("result") != writer.NOTHING and (last := self.log.last_user()):
            # Asked of whoever writes the page, and taken (the turn is the last there is, as for the expert: expert).
            self.watching["turn"] = last["id"]  # it says it has asked, and has: nothing for the watcher to take up
            last["built"] = True  # a stream opened after this is told so: see begin
        if found is not None:
            await self.give(link, body["toolUseId"], found)
        elif name != prompts.LEAVE:
            self.on.spawn(self.expert(body, link))

    async def content_ended(self, link: wire.Link, body: dict) -> None:
        """The end of something said: cut short by the user, or the last of a voice that is being shortened."""
        if body.get("stopReason") == "INTERRUPTED" and await self.on.interrupted(ended=True):
            return  # what was left of it has been dropped
        if body.get("type") == "AUDIO":
            await self.on.voice_over(self.unit)

    async def pump(self, link: wire.Link) -> None:
        """Hear a stream out; if it ends while it is still the conversation's, say so."""
        reason: Exception | None = None
        try:
            await self.down(link)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001
            reason = error
        self.over_for(link, reason)

    async def switch(self, calm: bool = False, spare: bool = False) -> bool:
        """Go on in a new stream that has been told the conversation so far; the old one is let go.

        Opening one takes a second or so. ``calm``: if in that time the conversation has gone on,
        or the expert has been asked (whose answer only the stream that asked can be given),
        the new stream is given up, and False returned.
        """
        async with self.replacing:
            return await self._switch(calm, spare)

    async def _switch(self, calm: bool, spare: bool) -> bool:
        old = self.current
        history, summary = self.told()
        fresh = await self.connect(history, summary)
        if calm and (self.talk.waiting or self.opus or self.on.calling or history != self.told()[0]):
            self.on.aside(fresh.close())
            return False
        try:
            if self.hearing:  # in the middle of a sentence: the new stream hears its beginning too
                fresh.fresh, fresh.whose, fresh.speaker, fresh.ended = False, old.whose, old.speaker, old.ended
                for frame in list(self.recent):
                    await fresh.send(wire.audio(frame))
        except BaseException:
            self.on.aside(fresh.close())  # never the conversation's: nobody else would close it
            raise
        self.current = fresh
        self.talk.renewed(fresh.knew)
        self.hearing = False
        unsaid, self.opus = self.opus, False
        self.pumps[id(fresh)] = asyncio.ensure_future(self.pump(fresh))
        if unsaid:
            # Only the stream that asked can be given the answer, and say it: this one is put the question again.
            print("  (the answer the expert had given went with the stream that asked: brought to this one)", flush=True)
            self.on.spawn(self.bring(unsaid))
        if spare:
            print(f"  (a spare stream told {len(history)} turns is ready)", flush=True)
        else:
            print(
                f"sonic stream renewed at {int(time.monotonic() - self.began)} s, with {len(history)} turns{' and a summary' if summary else ''}",
                flush=True,
            )
            self.on.tell(f"Stream renewed (carrying the last {len(history)} turns{' and a summary' if summary else ''})", "renew", done=True)
        self.on.aside(self.retire(old))
        return True

    async def retire(self, link: wire.Link) -> None:
        """Close a stream and hear it out: cancelled in the middle of a read, the HTTP client complains aloud."""
        await link.close()
        gone = self.pumps.pop(id(link), None)
        if gone:
            await asyncio.wait([gone], timeout=5)
            gone.cancel()
            await asyncio.gather(gone, return_exceptions=True)

    async def _renewing(self) -> None:
        """Before the model ends the stream, move to a new one, in a moment when nothing is going on."""
        every = float(os.environ.get("DUPLEX_SONIC_RENEW", RENEW))
        while True:
            await asyncio.sleep(every)
            patience = time.monotonic() + 60
            self.on.tell("Waiting to renew the stream (at a gap in the talk)", "renew")
            try:
                while True:
                    while time.monotonic() < patience and (self.talk.waiting or self.opus or self.hearing or self.on.playing(0.5)):
                        await asyncio.sleep(0.1)
                    if await self.switch(calm=time.monotonic() < patience):
                        break
                    print("  (the conversation went on while a new stream was being opened: trying again)", flush=True)
            except Exception as error:  # noqa: BLE001 - the old stream goes on for as long as it lasts
                print(f"sonic stream not renewed: {error}", flush=True)
                self.on.tell(f"Could not renew the stream (the present one stays in use): {error}", "renew", done=True)

    async def expert(self, use: dict, link: wire.Link) -> None:
        """Opus answers what the model asked, as the tool's result.

        The call does not hold the conversation up: the model goes on listening and
        answering, and comes back to the question when the result arrives. It does not
        say that it is looking, and telling it to (a note slipped into the conversation)
        made it invent notes and answers of its own; so a word in its voice, recorded
        beforehand, is played instead, and the model's side of things stays as it is.
        """
        self.asks += 1
        after = (self.log.last_user() or {"id": 0})["id"]  # the turn it is asked for
        async with self.talk.asking():
            try:
                question = json.loads(use.get("content") or "{}").get("question", "")
            except ValueError:
                question = ""
            key = "ask-" + use.get("toolUseId", "")
            # Known limitation: while it waits, and the user goes on talking, the model may ask the same thing
            # again. Both are answered, the second some time after the first and by what has been said since.
            # Telling a repeated question from another one by its wording is not reliable (a rephrasing is
            # missed, two questions of one pattern are taken for one), and the conversation survives it.
            brought, self.carried = self.carried, None
            if brought and time.monotonic() < brought["until"]:
                # Asked already, of a stream that is gone, and answered: this stream was put the question to be given it.
                question, after = brought["question"], brought["after"]
                self.on.tell(f"Opus has answered already; giving it to Nova Sonic: {question}", key)
                answer = asyncio.get_running_loop().create_future()
                answer.set_result(brought["answer"])
            else:
                self.on.tell(f"Asking Opus: {question}", key)
                answer = self.on.spawn(_whole(self.on.think(question)))  # ends with the conversation, as this does
                brought = None
            if not brought:
                await self.on.hold()  # a word to wait by, in its voice: it says none itself
            found = await answer
            if not brought:
                await asyncio.sleep(float(os.environ.get("DUPLEX_EXPERT_DELAY", "0")))  # for trying out a slow answer
            if link is not self.current:
                print("  (the answer came after the stream that asked was replaced: brought to the one there is now)", flush=True)
                self.on.tell("Opus answered as the stream was renewed: the new stream is made to ask again, and says it", key, done=True)
                self.on.spawn(self.bring({"question": question, "answer": found, "after": after}))
                return
            # Marked before it is given, for the model may begin to say it at once; unmarked if it could not be given.
            given = self.opus = {"question": question, "answer": found, "after": after}
            try:
                await self.give(link, use["toolUseId"], {"answer": found})
            except BaseException:
                if self.opus is given:
                    self.opus = False
                self.on.tell("Opus answered, but the answer could not be given to Nova Sonic", key, done=True)
                raise
            self.on.tell("Opus answered; Nova Sonic says it", key, done=True)

    async def address(self, who: Any, before: Callable[[], None], tape: Callable[[float], list[tuple[float, bytes]]], after: float, check: Callable[[], None]):
        """``who`` has named the model in a meeting: it is given who's microphone from where that utterance began
        (``tape``: the frames after a time, as they are kept; ``after``: from when), and from then on.

        It can be told the talk so far only when a stream begins. If the current one was told all of it (a spare,
        opened in a pause), that one is used; otherwise a new one is opened now. ``before`` is done first, with no
        other stream being put in this one's place meanwhile; ``check`` raises if, the tape played, there is nobody to
        be given to after all. Whether a spare was ready, how many turns the stream was told, when it was open, and
        how many frames were played to it.
        """
        async with self.replacing:
            before()
            history, summary = self.told()
            old, link = self.current, self.current
            ready = self.current.told == history and not self.pumps[id(self.current)].done()
            if not ready:
                link = await self.connect(history, summary)
            opened = time.monotonic()
            try:
                link.whose = who  # from here on, though the floor is who's only once the tape is caught up with
                cursor, played = after, 0
                while True:  # what was said meanwhile too, until the tape has been caught up with
                    frames = tape(cursor)
                    if not frames:
                        break
                    for at, frame in frames:
                        await link.send(wire.audio(frame))
                        cursor, played = at, played + 1
                check()  # opening and playing took a moment
            except BaseException:
                if link is not old:
                    self.on.aside(link.close())  # never the conversation's: nobody else would close it
                raise
            if link is not old:
                self.current = link
                self.talk.renewed(link.knew)
                self.pumps[id(link)] = asyncio.ensure_future(self.pump(link))
                self.on.aside(self.retire(old))
            link.fresh = False  # played all at once, the beginning of speech may go unannounced; but it is being spoken to
        return ready, len(history), opened, played


def why(reason: BaseException | None) -> str:
    """How a stream ended, with the kind of error it was: the service's words alone do not say whose mistake it is."""
    return f"{type(reason).__name__}: {reason}" if reason else "closed by the model"


async def _whole(parts) -> str:
    return " ".join([part async for part in parts])
