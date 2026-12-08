"""A room's conversation with the model, from its first page coming in to its last going out."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import random
import re
import time
import uuid
from collections import deque

import aiohttp
import numpy as np

from .. import character, live, llm
from ..recognizers import TranscribeSession
from ..stretch import Stretch
from . import prompts, speech, transcript, wire
from .asides import Asides, is_loud
from .rooms import ROOMS, Participant, Room
from .watcher import unasked

DATA = re.compile(r"\s*[\[{]\s*[\[{\"]")  # the beginning of JSON, which nobody says

RENEW = 6.5 * 60  # seconds after which a stream is replaced: the model ends one at 8 minutes
DIGEST, KEEP = 40, 20  # with more turns than DIGEST not yet summarized, all but the last KEEP are
RETRY = 6  # turns after a summary that could not be made before another is tried
RECENT = 10  # turns a page coming into a room is shown word for word; what came before, it is given as a summary

FRAME = 24000  # bytes of the voice in one message to the page: half a second

GRACE = 20.0  # seconds a room is kept after its last page went away without saying goodbye, for it to come back
RELEASE = 1.5  # seconds of quiet after which, with several in a room and no meeting, whoever was speaking lets go of the model


async def conversation(room: Room, asked: dict, args, tts) -> None:
    # With another voice (VOICEVOX) the model's own is thrown away, and what it writes is read out instead.
    if tts:
        voice, speaker = wire.VOICES[0][0], int(asked["voice"]) if str(asked.get("voice", "")).isdigit() else 3
        persona = (asked.get("persona") or "").strip() or args.persona or llm.DEFAULT_PERSONA
        holds = speech.HOLDS_NODA if "のだ" in persona else speech.HOLDS
        clips_of = ("voicevox", speaker, holds)
    else:
        voice, speaker = asked.get("voice") if asked.get("voice") in dict(wire.VOICES) else wire.VOICES[0][0], 0
        persona = (asked.get("persona") or "").strip() or args.persona or live.PERSONA
        clips_of = voice
    # The names the model answers to in a meeting. Whether this is one is for whoever knows how many are in the
    # room: the page says so when the conversation starts, and may say otherwise at any time during it.
    callable_by = [transcript.plain(name) for name in (args.sonic_gate or "").split(",") if transcript.plain(name)] if args.sonic_transcribe else []
    gated = asked.get("gate") if isinstance(asked.get("gate"), bool) else args.sonic_gate_start == "on"
    names = list(callable_by) if gated else []  # empty: everything said is for the model

    def post(data: dict) -> None:
        """To every page, without waiting for it."""
        sending = asyncio.ensure_future(room.send_json(data))
        sending.add_done_callback(lambda task: task.cancelled() or task.exception())

    def tell(text: str, key: str = "", done: bool = False) -> None:
        """What is going on behind the voice, for the page to show: with a key, something that takes a while, until done."""
        post({"type": "activity", "text": text, "key": key, "done": done})

    members = room.members
    people: dict[str, Participant] = {}  # everyone who has been in the room, by id: their turns are closed on their own clocks
    floor: dict = {"p": None, "was": None}  # whose microphone the model hears now, and last
    asides = [Asides(kept=args.sonic_asides == "keep")]  # of whoever has the floor

    def spoken(turn: dict) -> str:
        """A turn for a reader of the transcript: both hearings, and with several in the room, who said it."""
        text = transcript.both(turn)
        return f"{turn['name']}：{text}" if room.many and turn["role"] == "user" and turn.get("name") else text

    def named(turn: dict) -> dict:
        return {"name": turn["name"]} if room.many and turn.get("name") else {}

    def roster() -> dict:
        return {"type": "room.members", "room": room.key, "members": [p.name for p in members],
                "floor": floor["p"].name if floor["p"] else None, "many": room.many}

    def give(p: Participant | None) -> None:
        """The model hears ``p``'s microphone from now on (None: nobody's)."""
        if floor["p"] is p:
            return
        floor["p"] = p
        room.floor = p.name if p else None
        if p:
            floor["was"], p.quiet = p, 0.0
            asides[0] = Asides(kept=args.sonic_asides == "keep")
        if room.many:
            print(f"floor: {p.name if p else 'nobody'}", flush=True)
            post(roster())

    async def connect(history: list[dict], summary: str = "") -> wire.Link:
        """A stream to the model, told who it is and what has been said so far, and listening."""
        link = await wire.open(args.aws_region, args.aws_profile, told=history)
        past: list[dict] = []
        how = args.sonic_history
        for index, turn in enumerate(history if how != "script" else []):
            said = turn["text"]
            if how == "reminder" and turn["role"] == "user" and index + 1 < len(history) and history[index + 1].get("asked"):
                said += "\n<system-reminder>この発言には ask_expert を呼んで、届いた答えを伝えた。</system-reminder>"
            past += wire.text(f"past-{index}", "USER" if turn["role"] == "user" else "ASSISTANT", said)
        tools = [wire.tool(prompts.TOOL, "知識、計算、調べもの、考える必要のある質問を、裏の係に聞く。",
                           {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]})]
        if names:
            tools.append(wire.tool(prompts.LEAVE, "自分とのやりとりが終わったとき、または聞こえた発言が自分に向けたものでないときに、会話から下がって聞くだけに戻る。",
                                   {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]}))
        if args.sonic_body == "sonic":
            tools.append(character.SPEC)
        await link.send(
            {"sessionStart": {
                "inferenceConfiguration": {"maxTokens": 1024, "topP": 0.9, "temperature": 0.7},
                "turnDetectionConfiguration": {"endpointingSensitivity": args.sonic_endpointing},
            }},
            {"promptStart": {
                "promptName": wire.PROMPT,
                "textOutputConfiguration": wire.PLAIN,
                "audioOutputConfiguration": {**wire.AUDIO, "voiceId": voice},
                "toolUseOutputConfiguration": {"mediaType": "application/json"},
                "toolConfiguration": {"tools": tools},
            }},
            *wire.text("system", "SYSTEM", prompts.INSTRUCTIONS.format(persona=persona, pace=live.PACES[args.pace])
                       + (character.BODY_TOOL if args.sonic_body == "sonic" else character.BODY)
                       + (prompts.MEETING.format(name=names[0]) if names else "")
                       + (prompts.ROOM if room.many else "")
                       + (transcript.script(history) if how == "script" and history else "")
                       + (f"\n\nこの会話の、前のほうの覚え書き（ここより後のやりとりは続けて渡す）:\n{summary}" if summary else "")),
            *past,
            wire.microphone(),
        )
        return link

    def history_of(those: list[dict]) -> list[dict]:
        return transcript.history(those, named=room.many)

    turns: list[dict] = transcript.seeded()  # the transcript, for Opus and for the next stream

    async def moved(event: dict) -> None:
        """The creature in the pages' room is to move: said when, after the last words heard."""
        print(f"  {(now() - state['heard']) / 1000:5.2f} s  [moved] {json.dumps({k: v for k, v in event.items() if k != 'type'}, ensure_ascii=False)}", flush=True)
        await avatar.move(event)

    avatar = character.Body(room.send_json)  # where the creature is, the same on every page in the room
    # Who moves it: Haiku on what the voice says (Director), or the voice itself through its tool (--sonic-body sonic).
    director = character.Director(moved) if args.sonic_body == "haiku" else None
    opening = time.monotonic()
    try:
        current = await connect(history_of(turns))
    except Exception as error:  # noqa: BLE001 - not signed in, no access to the model, ...
        print(f"sonic session failed: {error}", flush=True)
        if ROOMS.get(room.key) is room:
            del ROOMS[room.key]
        while not room.inbox.empty():  # whoever has come meanwhile is told, and let go
            p, what = room.inbox.get_nowait()
            if what == "join" and not p.ws.closed:
                await p.ws.send_json({"type": "error", "error": {"message": f"Nova Sonic を始められません: {error}"}})
                await p.ws.close()
        return

    async def send(*events: dict) -> None:
        """To the stream that is the conversation's now."""
        await current.send(*events)

    began = time.monotonic()
    marked: set[str] = set()

    def mark(what: str) -> None:
        """When something first happens in the room: where a slow beginning goes."""
        if what not in marked:
            marked.add(what)
            print(f"  ({what}: {time.monotonic() - began:.2f} s into the room)", flush=True)

    print(f"  (the first stream opened in {began - opening:.2f} s)", flush=True)
    if clips_of not in speech.HOLD:
        speech.HOLD[clips_of] = []
        # Kept: a task nobody holds may be thrown away before it is done.
        speech.MAKING.append(asyncio.ensure_future(speech.synthesize(tts, speaker, holds, speech.HOLD[clips_of]) if tts else speech.record(args, voice)))
    print(f"sonic session  {wire.MODEL}  {f'VOICEVOX {speaker}' if tts else voice}  room {room.key}", flush=True)

    async def admit(p: Participant) -> None:
        """A page comes into the room: it gets its own ears, the talk so far, and who else is there."""
        members.append(p)
        people[p.id] = p
        if args.sonic_transcribe:
            # A second pair of ears: the model hears Japanese less well than Amazon Transcribe does, and what
            # it hears cannot be corrected; but what is kept of the conversation can be Transcribe's.
            p.ears = TranscribeSession(args.aws_region, args.aws_profile, vocabulary=args.transcribe_vocabulary)
            p.ears.on_result = lambda start, end, text, partial: heard(p, start, end, text, partial)
        if len(members) > 1 and not room.many:
            room.many = True  # from here on, who said what is kept; the model is told so when a stream next begins
        print(f"room {room.key}: {p.name} came in ({len(members)} in the room)", flush=True)
        await room.send_json({"type": "session.started", "session": {"id": "sonic"}, "room": room.key, "name": p.name}, to=[p])
        await room.send_json(avatar.state(), to=[p])  # where the creature is now, walking or not
        if len(people) > 1:
            # The last few turns word for word, and a summary of the rest: the same for whoever comes in, first time or back.
            cut = max(0, len(turns) - RECENT)
            past = [{"role": t["role"], "text": t["text"].strip(), **({"id": t["id"]} if t.get("id") else {}), **named(t)}
                    for t in turns[cut:] if t["text"].strip()]
            await room.send_json({"type": "room.history", "turns": past, "earlier": cut > 0}, to=[p])
            if cut:
                summing = asyncio.ensure_future(catch_up(p, cut))
                summing.add_done_callback(lambda task: task.cancelled() or task.exception())
            tell(f"{p.name} が入った（声と人物は、この部屋を始めた人の設定のまま）")
        else:
            tell("Nova Sonic につながった" + ("（Transcribe も聞いている）" if args.sonic_transcribe else ""))
        post(roster())

    async def leave(p: Participant) -> None:
        """A page has gone: its turns are closed, and the floor is let go if it had it."""
        if p not in members:
            return
        members.remove(p)
        for turn in turns:
            if turn["role"] == "user" and turn.get("who") == p.id and turn["close"] == float("inf"):
                turn["close"] = p.at()
        if floor["p"] is p:
            give(None)
        if p.ears:
            closing = asyncio.ensure_future(p.ears.close())
            closing.add_done_callback(lambda task: task.cancelled() or task.exception())
        print(f"room {room.key}: {p.name} left ({len(members)} in the room)", flush=True)
        if members:
            tell(f"{p.name} が出た")
            post(roster())

    def now() -> int:
        return int((time.monotonic() - began) * 1000)

    # The model has no dial for how fast it speaks, and does not speed up when asked: its voice is shortened here.
    faster = Stretch(args.speed) if args.speed and args.speed > 1.01 and not tts else None
    memo = {"text": "", "upto": 0, "busy": False, "after": 0}  # the summary of turns[:upto]; after: no new try before this many turns
    digest_over, keep = (int(n) for n in os.environ.get("DUPLEX_SONIC_DIGEST", f"{DIGEST},{KEEP}").split(","))
    state = {"heard": 0, "speaking": False, "opus": False, "mute": False, "until": 0.0, "cut": 0, "hearing": False, "asking": 0, "asks": 0}
    lines: asyncio.Queue = asyncio.Queue()  # what the model wrote, to be read out by the other voice
    # A meeting: the model is given the microphone only from an utterance that names it; the ears hear everything.
    gate = {"open": not names, "opening": False, "touched": 0.0}
    recent: deque[bytes] = deque(maxlen=150)  # the microphone's last 3 s, as the model heard them
    loop = asyncio.get_running_loop()
    ended: list[asyncio.Future] = [loop.create_future()]  # resolves when the current stream ends by itself

    async def play(pcm: bytes) -> None:
        """The voice, to every page; and until when they will be playing it, as far as can be told from here."""
        state["until"] = max(time.monotonic() + 0.25, state["until"]) + len(pcm) / 48000
        for at in range(0, len(pcm), FRAME):  # a sentence in one frame is more than some carriers pass
            await room.send_bytes(pcm[at:at + FRAME])

    async def hush() -> None:
        """Someone has cut in: what is waiting to be played, or to be read out, is dropped, on every page."""
        state["until"], state["cut"] = 0.0, state["cut"] + 1
        while not lines.empty():
            lines.get_nowait()
        if faster:
            faster.reset()
        await room.send_json({"type": "clear"})

    over = args.sonic_asides == "over"

    async def stopped() -> None:
        """The model has stopped at a sound from the user, and what it had not yet said is gone from its side.

        Mostly its side is ahead: the words (and the voice) of a reply come long before they are played.
        So when asides are to be talked over, what has arrived is played to the end; only a sound that
        lasts (see ``up``) puts the voice down.
        """
        if over:
            if time.monotonic() < state["until"]:
                print("  (the model stopped at a sound; what it had begun to say is said to the end)", flush=True)
        else:
            await hush()

    async def read() -> None:
        """The other voice reads what the model writes, a phrase or two at a time so that it starts soon."""
        while True:
            cut, text = await lines.get()
            for piece in speech.pieces(text):
                if cut != state["cut"]:
                    break
                began = False
                try:
                    # As the engine makes it, where it can: the beginning is heard while the rest is still being made.
                    async for samples in tts.stream(piece, speaker):
                        if cut != state["cut"]:
                            break
                        if not began:
                            began = True
                            print(f"  {(now() - state['heard']) / 1000:5.2f} s  [voicevox] {piece}", flush=True)
                        await play(speech.pcm16(samples))
                except Exception as error:  # noqa: BLE001
                    print(f"  (not read{' to the end' if began else ''}: {piece}: {error})", flush=True)
                    continue
                if cut != state["cut"]:
                    break

    def close(turn: dict) -> None:
        """What is heard from here on belongs to a later turn: closed on its speaker's clock."""
        who = people.get(turn.get("who", ""))
        turn["close"] = who.at() if who else 0.0

    def note(role: str, text: str, who: Participant | None = None) -> dict:
        """A turn of the transcript, begun or gone on with. The user's: what the model heard, until the ears say otherwise.

        A user's turn is someone's: ``who``, or whoever the model is hearing (or heard last).
        """
        if role == "user":
            who = who or floor["p"] or floor["was"]
            for turn in reversed(turns):  # this one's turn still open, if nothing has been said back since
                if turn["role"] != "user":
                    break
                if turn.get("who") == (who.id if who else None) and turn["close"] == float("inf"):
                    turn["sonic"] += text
                    turn["text"] = turn["sonic"]
                    return turn
            turns.append({"role": role, "text": text, "sonic": text, "heard": "", "close": float("inf"), "id": len(turns) + 1,
                          **({"who": who.id, "name": who.name} if who else {})})
        else:
            last = turns[-1] if turns else None
            if last and last["role"] == role:
                last["text"] += text
                return last
            for turn in turns:
                if turn["role"] == "user" and turn["close"] == float("inf"):
                    close(turn)
            turns.append({"role": role, "text": text})
        if len(turns) - memo["upto"] > digest_over and not memo["busy"] and len(turns) >= memo["after"]:
            memo["busy"] = True
            memo["task"] = asyncio.ensure_future(digest())  # kept: a task nobody holds may be thrown away before it is done
        return turns[-1]

    def heard(p: Participant, start: float, end: float, text: str, partial: bool) -> None:
        """What ``p``'s ears made of a stretch of its microphone: it replaces the model's hearing of the turn of p's it falls in."""
        if not text.strip():
            return
        mark("Transcribe's first result")
        p.ear["reach"] = max(p.ear["reach"], end)
        if names and not gate["open"] and not gate["opening"] and any(name in transcript.plain(text) for name in names):
            gate["opening"] = True
            calling = asyncio.ensure_future(call(p, start, end))
            calling.add_done_callback(lambda task: task.cancelled() or task.exception())
        if partial:
            p.ear["partial"] = ((start + end) / 2, text)
            return
        p.ear["partial"] = None
        middle = (start + end) / 2
        turn = next((t for t in turns if t["role"] == "user" and t.get("who") == p.id and t["close"] > middle), None)
        if turn is None:  # the model made nothing of it: an aside kept from it, a word it let pass, or someone it was not hearing
            turn = note("user", "", who=p)
        turn["heard"] += text
        turn["text"] = turn["sonic"] if turn["sonic"].strip() else turn["heard"]
        print(f"transcribe <- {f'{p.name}: ' if room.many else ''}{text}"
              + (f"   (sonic: {turn['sonic'].strip()})" if turn["sonic"].strip() else "   (sonic: nothing)"), flush=True)
        post({"type": "session.input_transcript.other", "turn": turn["id"], "text": turn["heard"], "same": transcript.same(turn["heard"], turn["sonic"]),
              **named(turn)})

    async def script() -> list[dict]:
        """The transcript for Opus: both hearings of what was said, the ears' of the words just said final or not."""
        listening = [p for p in members if p.ears]
        patience = time.monotonic() + 0.6
        while any(p.ear["reach"] < p.ear["ended"] - 0.5 for p in listening) and time.monotonic() < patience:
            await asyncio.sleep(0.02)
        copy = [dict(turn) for turn in turns]
        for p in listening:
            last = next((turn for turn in reversed(copy) if turn["role"] == "user" and turn.get("who") == p.id), None)
            if last and p.ear["partial"] and p.ear["partial"][0] < last["close"]:
                last["heard"] += p.ear["partial"][1]
        return [{"role": turn["role"], "text": spoken(turn)} for turn in copy]

    async def summarize(base: dict, upto: int, readers: bool = False) -> str:
        """Haiku's summary of turns[:upto], from ``base`` (one of turns[:base["upto"]]) and the turns after it; empty if it wrote none.

        For the model to go on from (memo), or, with ``readers``, for people coming into the room (recap).
        """
        user, voice = ("話した人", "声の主") if readers else ("相手", "話し手")
        script = "\n".join(f"{user if t['role'] == 'user' else voice}: {spoken(t)}" for t in turns[base["upto"]:upto])
        known = ("ここまでの話" if base.get("readers") else "これまでの覚え書き") if base["text"] else ""
        reply = await llm.client().messages.create(
            model=llm.FAST, max_tokens=4000, system=prompts.RECAP if readers else prompts.SUMMARY,
            messages=[{"role": "user", "content": (f"{known}:\n{base['text']}\n\n" if known else "") + f"書き起こし:\n{script}"}],
            # Left to think, it now and then thinks the tokens it may write away over something odd in the talk, and writes nothing.
            thinking={"type": "disabled"},
        )
        text = "".join(block.text for block in reply.content if block.type == "text").strip()
        if reply.stop_reason != "end_turn" or not text:
            print(f"  (Haiku's summary not kept: it stopped on {reply.stop_reason} after {reply.usage.output_tokens} tokens, "
                  f"with {len(text)} characters written, in {[block.type for block in reply.content]})", flush=True)
            return ""
        return text

    # What a page coming into the room is told of the turns before the last RECENT: a summary for people, which
    # goes on from the last one, or from memo (the model's own notes) where that reaches further.
    recap: dict = {"text": "", "upto": 0, "making": None, "readers": True}

    async def recalled(upto: int) -> str:
        """A summary of turns[:upto] for people, made once however many come in meanwhile; empty if none could be made."""
        if recap["upto"] >= upto and recap["text"]:
            return recap["text"]
        if recap["making"] is None or recap["making"][0] != upto:
            base = recap if recap["text"] and recap["upto"] >= memo["upto"] else memo
            recap["making"] = (upto, asyncio.ensure_future(summarize(dict(base), upto, readers=True)))
        making = recap["making"][1]
        try:
            text = await asyncio.shield(making)
        except Exception as error:  # noqa: BLE001 - the page goes without
            print(f"  (no summary for a page coming in: {error})", flush=True)
            text = ""
        finally:
            if recap["making"] and recap["making"][1] is making:
                recap["making"] = None
        if text and upto > recap["upto"]:
            recap["text"], recap["upto"] = text, upto
            print(f"  [haiku] summary of the first {upto} turns, for a page coming in: {text}", flush=True)
        return text

    async def catch_up(p: Participant, upto: int) -> None:
        """Tell a page that has come in what was said before what it was shown."""
        text = await recalled(upto)
        if p in members:
            await room.send_json({"type": "room.summary", "text": text}, to=[p])

    async def digest() -> None:
        """Haiku writes down what the older turns said, so that a new stream need not be told them word for word."""
        upto = len(turns) - keep
        tell("Haiku が古い会話を要約している", "digest")
        try:
            text = await summarize(memo, upto)
            if text:
                memo["text"], memo["upto"] = text, upto
                print(f"  [haiku] summary of the first {upto} turns: {text}", flush=True)
                tell(f"Haiku が最初の {upto} 発言を要約した", "digest", done=True)
        except BaseException as error:  # noqa: BLE001 - the turns are still there, word for word
            print(f"  (not summarized: {type(error).__name__}: {error})", flush=True)
            if not isinstance(error, Exception):
                raise
        finally:
            if memo["upto"] != upto:
                memo["after"] = len(turns) + RETRY  # not again at every turn
                tell("要約できなかった（発言はそのまま残る）", "digest", done=True)
            memo["busy"] = False

    async def expert(use: dict, link: wire.Link) -> None:
        """Opus answers what the model asked, as the tool's result.

        The call does not hold the conversation up: the model goes on listening and
        answering, and comes back to the question when the result arrives. It does not
        say that it is looking, and telling it to (a note slipped into the conversation)
        made it invent notes and answers of its own; so a word in its voice, recorded
        beforehand, is played instead, and the model's side of things stays as it is.
        """
        state["asking"] += 1
        state["asks"] += 1
        after = next((turn["id"] for turn in reversed(turns) if turn["role"] == "user"), 0)  # the turn it is asked for
        await avatar.asking(True)
        try:
            try:
                question = json.loads(use.get("content") or "{}").get("question", "")
            except ValueError:
                question = ""
            key = "ask-" + use.get("toolUseId", "")
            # Known limitation: while it waits, and the user goes on talking, the model may ask the same thing
            # again. Both are answered, the second some time after the first and by what has been said since.
            # Telling a repeated question from another one by its wording is not reliable (a rephrasing is
            # missed, two questions of one pattern are taken for one), and the conversation survives it.
            tell(f"Opus に質問: {question}", key)
            answer = asyncio.ensure_future(_whole(live.think(await script(), question, tell=tell)))
            clips = speech.HOLD.get(clips_of)
            if clips and not state["speaking"]:
                # Never the one said last: the same words twice running sound like a machine.
                phrase, pcm = random.choice([clip for clip in clips if clip[0] != state.get("held")] or clips)
                state["held"] = phrase
                note("assistant", phrase + " ")
                print(f"  {(now() - state['heard']) / 1000:5.2f} s  [clip] {phrase}", flush=True)
                await room.send_json({"type": "session.output_transcript.delta", "delta": phrase + " ", "start_ms": now()})
                await play(pcm if tts else speech.paced(pcm, args.speed))
            found = await answer
            await asyncio.sleep(float(os.environ.get("DUPLEX_EXPERT_DELAY", "0")))  # for trying out a slow answer
            if link is not current:
                print("  (the answer came after the stream that asked was replaced: not told)", flush=True)
                tell("Opus の答えが届いたが、つなぎ直しと重なって伝えられなかった", key, done=True)
                return
            state["opus"] = {"question": question, "answer": found, "after": after}
            tell("Opus の答えが届いた。Nova Sonic が伝える", key, done=True)
            await link.send(*wire.tool_result(use["toolUseId"], {"answer": found}, "tool-" + uuid.uuid4().hex[:8]))
        finally:
            state["asking"] -= 1
            if not state["asking"]:
                await avatar.asking(False)

    watching = {"busy": False, "again": False, "turn": 0, "wrote": "", "told": (0, 0)}

    async def oversee() -> None:
        """Haiku reads what the voice has just said, and what it should have asked the expert and did not is asked of it again.

        The voice now and then says it is asking and calls nothing, or lets a question go by that came just as
        an answer did. Its instructions forbid both, and it does both. So the question is put to it once more, in
        writing, as the user's: it then asks the expert in the usual way, and the answer comes back as any other.
        Once for a turn of the user's: if that does not make it ask, nothing will.
        """
        if watching["busy"]:
            watching["again"] = True  # what has been said meanwhile is read next
            return
        watching["busy"] = True
        try:
            while True:
                watching["again"] = False
                link, asks = current, state["asks"]
                last = next((turn for turn in reversed(turns) if turn["role"] == "user"), None)
                if last and last["id"] != watching["turn"] and not state["asking"] and gate["open"] and not link.fresh:
                    began = time.monotonic()
                    recent = [{"role": t["role"], "text": spoken(t), **({"asked": t["asked"]} if t.get("asked") else {})}
                              for t in turns[-6:] if t["text"].strip()]
                    try:
                        kind, question = await unasked(recent)
                    except Exception as error:  # noqa: BLE001 - the conversation goes on unwatched
                        print(f"  (not watched: {error})", flush=True)
                        kind, question = "", ""
                    if kind == "B" and not (watching["told"][1] == last["id"] != watching["told"][0]):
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
                    while question and time.monotonic() < patience and (not lines.empty() or time.monotonic() < state["until"] + 0.3):
                        await asyncio.sleep(0.1)
                    still = next((turn for turn in reversed(turns) if turn["role"] == "user"), None)
                    if (question and link is current and asks == state["asks"] and not state["asking"] and still is last
                            and not state["hearing"] and gate["open"]):
                        watching["turn"], watching["wrote"] = last["id"], question
                        print(f"  {time.monotonic() - began:5.2f} s  [watch] not asked of the expert, so put to the voice again: {question}", flush=True)
                        tell(f"Haiku: 裏の係に聞いていなかったので、聞き直させた: {question}")
                        await link.send(*wire.text("again-" + uuid.uuid4().hex[:8], "USER", question, interactive=True))
                    elif question:
                        print(f"  (the watcher's question came too late to be put: {question})", flush=True)
                if not watching["again"]:
                    break
        finally:
            watching["busy"] = False

    overseeing: set[asyncio.Future] = set()  # kept: a task nobody holds may be thrown away before it is done

    def watch_said() -> None:
        task = asyncio.ensure_future(oversee())
        overseeing.add(task)
        task.add_done_callback(lambda done: (overseeing.discard(done), done.cancelled() or done.exception()))  # the conversation may end first

    async def up() -> None:
        """What the pages send, in the order it arrives: who comes and goes, their microphones, what they ask for.

        Returns when the room is empty: at once when the last one says goodbye, after GRACE when it just went away.
        """
        while True:
            try:
                p, message = await (asyncio.wait_for(room.inbox.get(), GRACE) if not members and people else room.inbox.get())
            except asyncio.TimeoutError:
                print(f"room {room.key}: nobody came back", flush=True)
                return
            if message == "join":
                await admit(p)
                continue
            if message is None:
                await leave(p)
                continue
            if p not in members:
                continue
            if message.type == aiohttp.WSMsgType.BINARY:
                await hear(p, message.data)
            elif message.type == aiohttp.WSMsgType.TEXT:
                event = json.loads(message.data)
                if event.get("type") == "session.close":
                    if members == [p]:
                        return  # the last one: the conversation is over
                    await room.send_json({"type": "session.closed", "usage": {"seconds": int(time.monotonic() - began)}}, to=[p])
                    await p.ws.close()  # and its socket's end takes it out of the room
                if event.get("type") == "session.gate":
                    regating = asyncio.ensure_future(regate(bool(event.get("on"))))
                    regating.add_done_callback(lambda task: task.cancelled() or task.exception())

    async def hear(p: Participant, data: bytes) -> None:
        """A frame of ``p``'s microphone: its ears hear all of it; the model, only whoever has the floor.

        The model hears one microphone. In a meeting, the floor is given to whoever names it (see ``call``).
        Otherwise, alone in the room, one has it all the time; with several, whoever speaks up when nobody has it,
        until RELEASE of quiet. Frames of nobody's keep the stream alive as silence, at the pace of the first page.
        """
        mark("a microphone's first frame")
        if room.inbox.qsize() > 50:
            mark("more than a second of the microphones waiting")
        if p.ears:  # all of it, asides too
            p.ears.feed(np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768)
        pacer = members[0] is p
        if names:
            p.tape.append((p.at(), data))
            if not gate["open"] or floor["p"] is not p:
                if pacer and not gate["opening"] and not (gate["open"] and floor["p"]):
                    await send(wire.SILENCE)  # nothing of the meeting
                return
        else:
            loud = is_loud(data)
            if floor["p"] is None:
                if len(members) == 1 or loud:
                    give(p)
                    for frame in list(p.lately):  # the beginning of what it said, just before it was loud enough
                        recent.append(frame)
                        await send(wire.audio(frame))
            p.lately.append(data)
            if floor["p"] is not p:
                if floor["p"] is None and pacer:
                    await send(wire.SILENCE)
                return
            p.quiet = 0.0 if loud else p.quiet + len(data) / 48000
            if len(members) > 1 and p.quiet > RELEASE and not state["hearing"]:
                give(None)  # after this frame
        playing = time.monotonic() < state["until"]
        frames = asides[0].feed(data, playing)
        if args.sonic_asides != "keep":
            frames = [data]  # the model hears everything; "over": the asides are only told from interruptions
        if asides[0].meant:
            # More than an aside: the voice stops now, before the model has even heard why.
            asides[0].meant = False
            if playing and args.sonic_asides != "pass":
                await hush()
        for frame in frames:
            recent.append(frame)
            await send(wire.audio(frame))
            mark("the first frame to the model")

    async def regate(on: bool) -> None:
        """A meeting from here on (the model answers only when named), or a conversation with one person again."""
        if on == bool(names):
            return
        if on and not callable_by:
            tell("会議モードにできない（サーバーに呼び名が設定されていない）")
            return
        shut()
        names[:] = callable_by if on else []
        gate["open"], gate["opening"] = not on, False
        for p in members:
            p.tape.clear()
        print(f"gate {'on: the model answers when named' if on else 'off: the model hears everything'}", flush=True)
        tell("会議モードにした（名前を呼ばれたときだけ答える）" if on else "1 対 1 に戻した（すべての発言に答える）")
        try:
            await switch()  # the instructions and the tools of a meeting are a stream's from its beginning
        except Exception as error:  # noqa: BLE001
            print(f"  (no new stream for it: {error})", flush=True)

    async def down(link: wire.Link) -> None:
        stage, role = "", ""
        async for kind, body in link.events():
            if link is not current:
                continue  # let go: only heard out to its end
            if kind == "userSpeechStart":
                link.fresh = False
            elif link.fresh and kind in ("audioOutput", "toolUse", "textOutput"):
                # A new stream, told the conversation so far, tends to answer its last turn over again
                # (and to ask the expert again): until the user speaks, it has nothing to say.
                continue
            if kind == "audioOutput":
                if state["mute"] or tts:
                    continue
                state["speaking"] = True
                voice_pcm = base64.b64decode(body["content"])
                if faster:
                    voice_pcm = faster.feed(voice_pcm)
                if voice_pcm:
                    await play(voice_pcm)
            elif kind == "userSpeechStart":
                mark("the model heard speech begin")
                state["hearing"], gate["touched"] = True, time.monotonic()
            elif kind == "userSpeechEnd":
                mark("the model heard speech end")
                state["heard"], state["hearing"], gate["touched"] = now(), False, time.monotonic()
                if gate.get("called"):
                    print(f"  (the model took the utterance to be over {time.monotonic() - gate.pop('called'):.2f} s after its name was heard)", flush=True)
                if floor["p"]:
                    floor["p"].ear["ended"] = floor["p"].at()
            elif kind == "contentStart":
                role = body.get("role", "")
                stage = json.loads(body.get("additionalModelFields") or "{}").get("generationStage", "")
                if role == "ASSISTANT" and body.get("type") == "TEXT" and stage == "SPECULATIVE":
                    state["mute"] = False  # a new thing to say: its text comes before its voice
            elif kind == "textOutput":
                text = body.get("content", "")
                if '"interrupted"' in text:
                    await stopped()
                elif role == "USER" and watching["wrote"] and transcript.plain(text) == transcript.plain(watching["wrote"]):
                    watching["wrote"] = ""  # what was written to it (oversee), not what anyone said
                elif role == "USER":
                    if over and time.monotonic() < state["until"] and len(transcript.plain(text)) > 5:
                        await hush()  # words, though not loud enough to have been taken for an interruption
                    turn = note("user", text)
                    await avatar.heard()
                    state["speaking"] = False
                    print(f"user       <- {text}", flush=True)
                    await room.send_json({"type": "session.input_transcript.delta", "delta": text, "end_ms": max(state["heard"], 1),
                                          "turn": turn["id"], **named(turn)})
                elif role == "ASSISTANT" and stage == "SPECULATIVE" and DATA.match(text):
                    # Now and then the model, tired of waiting, makes up the tool's result and would read it out, brackets and all.
                    state["mute"] = True
                    print(f"  (not said: {text[:60]}…)", flush=True)
                elif role == "ASSISTANT" and stage == "SPECULATIVE":
                    # What is about to be said; the same text comes again as FINAL once it has been.
                    said = note("assistant", text + " ")
                    if state["opus"]:  # what was asked of the expert for it, and answered
                        said.setdefault("asked", []).append({key: state["opus"][key] for key in ("question", "answer")})
                        # which turn of the user's it was asked for, and which is the last now that its answer is told
                        watching["told"] = (state["opus"]["after"], next((turn["id"] for turn in reversed(turns) if turn["role"] == "user"), 0))
                    if director:
                        director.said(turns)
                    watch_said()
                    await avatar.said(text)
                    gate["answered"] = True
                    state["until"] = max(state["until"], time.monotonic() + 1.5)  # its voice is on the way: not a quiet moment
                    wait = now() - state["heard"]
                    label = "nova-sonic → opus" if state["opus"] else "nova-sonic"
                    print(f"  {wait / 1000:5.2f} s  [{label}] {text}", flush=True)
                    if state["opus"]:
                        state["opus"] = False
                        await room.send_json({"type": "opus"})
                    await room.send_json({"type": "session.output_transcript.delta", "delta": text + " ", "start_ms": now()})
                    if tts:
                        state["speaking"] = True
                        lines.put_nowait((state["cut"], text))
            elif kind == "toolUse" and body.get("toolName") == character.NAME:
                # The voice moves itself: done at once, and told so at once, so that it need not wait to go on.
                event = character.event(body.get("content"))
                if event:
                    await moved(event)
                else:
                    print(f"  (move_self with nothing to do: {body.get('content')})", flush=True)
                await link.send(*wire.tool_result(body["toolUseId"], {"ok": True}, "tool-" + uuid.uuid4().hex[:8]))
            elif kind == "toolUse" and body.get("toolName") == prompts.LEAVE:
                # The model takes the exchange to be over, or the words not to be for it: it hears no more until it is named again.
                try:
                    reason = json.loads(body.get("content") or "{}").get("reason", "")
                except ValueError:
                    reason = ""
                if state["asking"] or state["opus"]:
                    print(f"  (the model would step back, but an answer it asked for is still to be given: {reason})", flush=True)
                elif gate["open"] and not gate["answered"]:
                    # Named, and it steps back without a word (going by how the talk before had ended): it is told to answer.
                    print(f"  (the model would step back just after being named: told to answer instead: {reason})", flush=True)
                    gate["answered"] = True
                    await link.send(*wire.tool_result(
                        body["toolUseId"], {"error": "いま名前を呼ばれたところなので、下がれない。呼ばれたことに声で応える。"}, "tool-" + uuid.uuid4().hex[:8]))
                elif gate["open"] and names:
                    gate["open"], link.fresh = False, True  # and whatever it says after all goes unsaid
                    shut()
                    print(f"gate closed by the model {(now() - state['heard']) / 1000:.2f} s after the last words: {reason}", flush=True)
                    tell(f"Nova Sonic が下がった（聞くだけに戻った）: {reason}")
            elif kind == "toolUse":
                asking = asyncio.ensure_future(expert(body, link))
                asking.add_done_callback(lambda task: task.cancelled() or task.exception())  # the conversation may end first
            elif kind == "contentEnd" and body.get("stopReason") == "INTERRUPTED" and not over:
                await hush()
            elif kind == "contentEnd" and body.get("type") == "AUDIO" and faster:
                rest = faster.flush()
                if rest:
                    await play(rest)

    async def pump(link: wire.Link) -> None:
        """Hear a stream out; if it ends while it is still the conversation's, say so."""
        reason: Exception | None = None
        try:
            await down(link)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001
            reason = error
        if link is current and not ended[0].done():
            ended[0].set_result(reason)

    pumps = {id(current): asyncio.ensure_future(pump(current))}

    async def switch(calm: bool = False, spare: bool = False) -> bool:
        """Go on in a new stream that has been told the conversation so far; the old one is let go.

        Opening one takes a second or so. ``calm``: if in that time the conversation has gone on,
        or the expert has been asked (whose answer only the stream that asked can be given),
        the new stream is given up, and False returned.
        """
        nonlocal current
        old = current
        history = history_of(turns[memo["upto"]:])
        fresh = await connect(history, memo["text"])
        if calm and (state["asking"] or state["opus"] or gate["opening"] or history != history_of(turns[memo["upto"]:])):
            asyncio.ensure_future(fresh.close())
            return False
        if state["hearing"]:  # in the middle of a sentence: the new stream hears its beginning too
            fresh.fresh = False
            for frame in list(recent):
                await fresh.send(wire.audio(frame))
        current = fresh
        state["hearing"] = False
        pumps[id(fresh)] = asyncio.ensure_future(pump(fresh))
        if spare:
            print(f"  (a spare stream told {len(history)} turns is ready)", flush=True)
        else:
            print(f"sonic stream renewed at {int(time.monotonic() - began)} s, with {len(history)} turns{' and a summary' if memo['text'] else ''}", flush=True)
            tell(f"接続をつなぎ直した（直近 {len(history)} 発言{'と要約' if memo['text'] else ''}を引き継ぎ）", "renew", done=True)
        asyncio.ensure_future(retire(old))
        return True

    async def call(p: Participant, start: float, end: float) -> None:
        """``p`` has named the model: it is given p's microphone from where that utterance began, and from then on.

        It can be told the talk so far only when a stream begins. If the current one was told all of it
        (a spare, opened in a pause), that one is used; otherwise a new one is opened now.
        """
        nonlocal current
        seen = gate["called"] = time.monotonic()
        try:
            for turn in turns:  # the talk so far ends where this utterance begins
                if turn["role"] == "user" and turn["close"] == float("inf"):
                    if turn.get("who") == p.id:
                        turn["close"] = start
                    else:
                        close(turn)
            history = history_of(turns[memo["upto"]:])
            old, link = current, current
            ready = current.told == history and not pumps[id(current)].done()
            if not ready:
                link = await connect(history, memo["text"])
            opened = time.monotonic()
            cursor, played = start - 0.3, 0
            while True:  # what was said meanwhile too, until the tape has been caught up with
                frames = [(at, frame) for at, frame in p.tape if at > cursor]
                if not frames:
                    break
                for at, frame in frames:
                    await link.send(wire.audio(frame))
                    cursor, played = at, played + 1
            if link is not old:
                current = link
                pumps[id(link)] = asyncio.ensure_future(pump(link))
                asyncio.ensure_future(retire(old))
            link.fresh = False  # played all at once, the beginning of speech may go unannounced; but it is being spoken to
            if p not in members:
                raise RuntimeError(f"{p.name} は出ていった")
            give(p)
            gate["open"], gate["touched"], gate["answered"] = True, time.monotonic(), False
            print(f"gate opened{f' by {p.name}' if room.many else ''}: the name was heard {end - start:.1f} s into the utterance; "
                  f"{'the spare stream was ready' if ready else f'a stream told {len(history)} turns was opened in {opened - seen:.2f} s'}; "
                  f"{played / 50:.1f} s of the microphone played to it in {time.monotonic() - opened:.2f} s", flush=True)
            tell(f"{f'{p.name} に' if room.many else ''}呼ばれたので Nova Sonic に聞かせている（{'予備の接続' if ready else f'接続に {opened - seen:.1f} 秒'}）")
        except Exception as error:  # noqa: BLE001
            print(f"gate not opened: {error}", flush=True)
            tell(f"呼ばれたが、Nova Sonic に聞かせられなかった: {error}")
        finally:
            gate["opening"] = False

    def shut() -> None:
        """The gate has closed: what is heard from here on is the meeting's, not part of the exchange."""
        for turn in turns:
            if turn["role"] == "user" and turn["close"] == float("inf"):
                close(turn)
        give(None)

    async def watch() -> None:
        """The gate closes when the exchange is over; and in a pause of the meeting, a stream that knows the talk so far is got ready."""
        while True:
            await asyncio.sleep(0.2)
            if not names:
                continue
            busy = state["asking"] or state["opus"] or state["hearing"]
            if gate["open"] and not busy and time.monotonic() - max(gate["touched"], state["until"]) > args.sonic_gate_linger:
                gate["open"] = False
                shut()
                print("gate closed", flush=True)
                tell("やりとりが終わったので、聞くだけに戻った")
            elif not gate["open"] and not gate["opening"] and not busy and args.sonic_gate_spare:
                quiet = all(p.at() - p.ear["reach"] > 1.5 and not p.ear["partial"] for p in members if p.ears)
                if quiet and current.told != history_of(turns[memo["upto"]:]):
                    try:
                        await switch(calm=True, spare=True)
                    except Exception as error:  # noqa: BLE001
                        print(f"  (no spare stream: {error})", flush=True)
                        await asyncio.sleep(5)

    async def retire(link: wire.Link) -> None:
        """Close a stream and hear it out: cancelled in the middle of a read, the HTTP client complains aloud."""
        await link.close()
        gone = pumps.pop(id(link), None)
        if gone:
            await asyncio.wait([gone], timeout=5)
            gone.cancel()

    async def renew() -> None:
        """Before the model ends the stream, move to a new one, in a moment when nothing is going on."""
        every = float(os.environ.get("DUPLEX_SONIC_RENEW", RENEW))
        while True:
            await asyncio.sleep(every)
            patience = time.monotonic() + 60
            tell("接続のつなぎ直しを待っている（会話の切れ目で行う）", "renew")
            try:
                while True:
                    while time.monotonic() < patience and (state["asking"] or state["opus"] or state["hearing"] or time.monotonic() < state["until"] + 0.5):
                        await asyncio.sleep(0.1)
                    if await switch(calm=time.monotonic() < patience):
                        break
                    print("  (the conversation went on while a new stream was being opened: trying again)", flush=True)
            except Exception as error:  # noqa: BLE001 - the old stream goes on for as long as it lasts
                print(f"sonic stream not renewed: {error}", flush=True)
                tell(f"つなぎ直せなかった（今の接続を使い続ける）: {error}", "renew", done=True)

    tasks = [asyncio.ensure_future(up()), asyncio.ensure_future(renew()), asyncio.ensure_future(avatar.live())] + ([asyncio.ensure_future(read())] if tts else [])
    if callable_by:
        tasks.append(asyncio.ensure_future(watch()))
    failure: Exception | None = None
    recovered = 0.0
    try:
        while True:
            await asyncio.wait([tasks[0], ended[0]], return_when=asyncio.FIRST_COMPLETED)
            if tasks[0].done():
                failure = tasks[0].exception()
                break
            # The stream ended under the conversation (its time was up, or it broke): go on in a new one, once.
            reason = ended[0].result()
            ended[0] = loop.create_future()
            if time.monotonic() - recovered < 30:
                failure = reason or RuntimeError("the stream keeps ending")
                break
            recovered = time.monotonic()
            print(f"sonic stream ended by itself ({reason}): starting another", flush=True)
            if state["opus"]:
                print("  (the answer the expert had given it went with it: not told)", flush=True)
                state["opus"] = False
            tell("接続が切れたので、つなぎ直している", "renew")
            try:
                await switch()
            except Exception as error:  # noqa: BLE001
                failure = error
                break
        if failure:
            print(f"sonic session ended: {failure}", flush=True)
            await room.send_json({"type": "error", "error": {"message": f"Nova Sonic との接続が切れました: {failure}"}})
    finally:
        if ROOMS.get(room.key) is room:
            del ROOMS[room.key]  # whoever comes from now on begins another
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        last, current = current, None
        await retire(last)
        for task in pumps.values():
            task.cancel()
        while not room.inbox.empty():  # whoever came in the meantime is in the room too, to be told it is over
            p, what = room.inbox.get_nowait()
            if what == "join":
                members.append(p)
        for p in members:
            if p.ears:
                await p.ears.close()
    seconds = int(time.monotonic() - began)
    print(f"sonic session closed: {seconds} s  room {room.key}", flush=True)
    await room.send_json({"type": "session.closed", "usage": {"seconds": seconds}})
    for p in list(members):
        if not p.ws.closed:
            await p.ws.close()


async def _whole(parts) -> str:
    return " ".join([part async for part in parts])
