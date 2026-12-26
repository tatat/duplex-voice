"""The engines a conversation can have (speaker.py): what each is called, its voices, who it is, and what it can do.

What differs from one engine to another outside the engine itself is said here, once: the server puts together the one
it was started with, a room's conversation goes by it, and the pages are told of it (``Engine.offer``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from . import live, llm, nova, voice
from .conversation import Conversation, Options
from .nova import speech
from .nova.sonic import Sonic
from .speaker import Listener, Speaker


@dataclass(frozen=True)
class Engine:
    """An engine, as the server was started with it."""

    id: str  # as the pages know it: what they keep of a person's choices is kept under it
    name: str  # in the log, and in what the pages are told of the conversation
    label: str  # over the page: the name, and whose voice it is
    says: str  # under each answer: the model that said it
    model: str  # in the log: the model's full name, where there is one
    persona: str  # who the voice is, when the page leaves it empty
    voice: str | int  # the voice it has, when the page names none
    make: Callable[[Listener], Speaker]
    voices: tuple[tuple[str, str], ...] = ()  # its own: (id, name)
    tts: Any = None  # the voices are this one's (tts.py), and not its own ...
    reads: bool = False  # ... which reads out what the model writes. (Not so: the engine uses it by itself.)
    hold: Callable[[str, str, int], object] | None = None  # has the words to wait by made: (persona, voice, speaker) -> what they are kept under
    called: tuple[str, ...] = ()  # the names it answers to in a meeting (none: it cannot be in one)
    meets: bool = False  # a conversation begins as a meeting, unless the page says otherwise
    past_asides: bool = False  # it stops at any sound, and what it had begun to say is played on over a short one
    once: bool = False  # it is told who it is only as the conversation begins
    nods: bool = False  # it makes short sounds of listening, which a page can do without
    webrtc: bool = False  # a page can exchange its voice with it directly
    continuous: bool = False  # its voice comes as it is to be heard, silence and all

    def chosen(self, asked: object) -> tuple[str, int]:
        """The voice a page asked for, or the one there is without: the engine's own, and the number of the one that
        reads for it (0: none does)."""
        given = str(asked) if asked is not None else ""
        if self.reads:
            return self.voices[0][0], int(given if given.isdigit() else self.voice)
        if self.tts:
            return given, 0  # the engine's to settle: it knows which there are
        return (given if given in dict(self.voices) else str(self.voice)), 0

    async def offer(self) -> dict:
        """What a page is told of it before a conversation (web/src/protocol.ts, ``Speakers``)."""
        return {
            "engine": self.id,
            "label": self.label,
            "says": self.says,
            "speakers": await self.tts.speakers() if self.tts else [{"id": one, "name": name} for one, name in self.voices],
            "default": self.voice,
            "persona": self.persona,
            "gate": {"name": self.called[0], "on": self.meets} if self.called else None,
            "nods": self.nods,
            "webrtc": self.webrtc,
            "continuous": self.continuous,
        }


def nova_sonic(args, tts=None) -> Engine:
    """``tts``: VOICEVOX, where it reads what the model writes."""
    return Engine(
        id="nova-sonic-voicevox" if tts else "nova-sonic",
        name="Nova Sonic",
        label="Nova Sonic × VOICEVOX" if tts else "Nova Sonic",
        says="sonic",
        model=nova.MODEL,
        persona=args.persona or (llm.DEFAULT_PERSONA if tts else voice.PERSONA),
        voice=_voicevox(args) if tts else nova.VOICES[0][0],
        make=lambda on: Sonic(on, args),
        voices=tuple(nova.VOICES),
        tts=tts,
        reads=tts is not None,
        hold=partial(speech.holding, args, tts),
        called=tuple(args.sonic_gate.split(",")) if args.sonic_gate and args.sonic_transcribe else (),
        meets=args.sonic_gate_start == "on",
        past_asides=True,
    )


def gpt_live(args) -> Engine:
    return Engine(
        id="gpt-live",
        name="GPT-Live",
        label="GPT-Live",
        says="gpt-live",
        model=args.live_model,
        persona=args.persona or voice.PERSONA,
        voice=live.VOICES[0][0],
        make=lambda on: live.Live(on, args),
        voices=tuple(live.VOICES),
        once=True,
        webrtc=True,
        continuous=True,
    )


def pipeline(args, tts, recognizer: Callable[[], Any], clips: Callable[[int], Awaitable[Any]]) -> Engine:
    """The first pipeline: a recognizer, Claude and a voice. ``recognizer``: makes one, for a conversation. ``clips``:
    the short sounds a voice has ready."""
    polly = args.tts == "polly"
    options = Options(
        speaker=args.speaker or 0 if polly else _voicevox(args),
        filler_ms=args.filler_ms,
        record_dir=args.record_dir,
        opener=args.opener,
        body=args.body,
        stream=args.stream,
        verbose=args.verbose,
    )
    return Engine(
        id=args.tts,
        name="パイプライン",
        label="Polly" if polly else "VOICEVOX",
        says="haiku",
        model="",
        persona=args.persona or (voice.PERSONA if polly else llm.DEFAULT_PERSONA),
        voice=options.speaker,
        make=lambda on: Conversation(on, recognizer, tts, clips, options),
        tts=tts,
        nods=True,
    )


def _voicevox(args) -> int:
    return 3 if args.speaker is None else args.speaker  # ずんだもん
