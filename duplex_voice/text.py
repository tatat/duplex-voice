"""What is decided from text alone: how to cut a reply into phrases to speak,
and what a (possibly unfinished) user utterance looks like."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator

_BREAK = re.compile(r"[、。！？!?,.…\n]+")
_SENTENCE_END = re.compile(r"[。！？!?\n]")
_SPOKEN = re.compile(r"[^\w\s、。！？!?,.ー〜…・「」『』%％]|[*_#`]")
_ASIDE = re.compile(r"[（(][^（()）]*[)）]")  # stage directions: "（少し間を置いて）"
_ASIDE_OPEN = re.compile(r"[（(]")
_ASIDE_LONGEST = 60  # an opened one is waited for this far; beyond, it is taken for text
_LABEL = re.compile(r"^\s*[^\s、。！？!?,.:：]{1,12}[:：]\s*")


def clean(text: str) -> str:
    """Drop what cannot be spoken: emoji, markdown marks, line breaks, asides in parentheses."""
    return re.sub(r"\s+", " ", _SPOKEN.sub("", _ASIDE.sub("", text))).strip()


async def phrases(deltas: AsyncIterator[str]) -> AsyncIterator[str]:
    """Cut streamed text into units to synthesize.

    The first unit ends at the first punctuation, so the voice starts early;
    the following ones are whole sentences, so each keeps its melody.
    """
    buffer, first, head = "", True, True
    async for delta in deltas:
        buffer += delta
        if head:  # a speaker label ("ハル: ...") an LLM may put before its answer
            if len(buffer) < 16 and not _BREAK.search(buffer):
                continue
            buffer, head = _LABEL.sub("", buffer), False
        # An aside goes before the text is cut, or the punctuation inside it would cut it open and leave it to be spoken.
        buffer = _ASIDE.sub("", buffer)
        opened = _ASIDE_OPEN.search(buffer)  # one still being written: the text is cut up to it
        aside = opened.start() if opened and len(buffer) - opened.start() <= _ASIDE_LONGEST else None
        while True:
            reach = len(buffer) if aside is None else aside
            pattern = _BREAK if first else _SENTENCE_END
            cut = next((m for m in pattern.finditer(buffer, 0, reach) if m.end() >= 2), None)
            if cut is None:
                break
            end = cut.end()
            while end < reach and _BREAK.match(buffer[end]):
                end += 1
            # Wait for the text after the punctuation: "。" may still grow into "。。。".
            if end == reach and aside is None:
                break
            unit, buffer = clean(buffer[:end]), buffer[end:]
            if aside is not None:
                aside -= end
            if re.search(r"\w", unit):
                first = False
                yield unit
    unit = clean(_LABEL.sub("", buffer) if head else buffer)
    if re.search(r"\w", unit):
        yield unit


# "うん", "そうそうそう", "へえ、なるほど": said over the assistant's voice these mean "go on", not "stop".
BACKCHANNEL = re.compile(
    r"^(?:(?:うん|ううん|はい|ええ|そう(?:です|だ)?(?:ね|よね|か)?|そっか|へ[えぇー]+|ふ[ー〜]*ん|ほ[うおー]+|お[おー]+|あ[あー]+"
    r"|なるほど(?:ね)?|たしかに|確かに|わかる|ほんと(?:に)?|まじ(?:で)?|マジ(?:で)?|いいね|すごい(?:ね)?|ん|mm+|uh[- ]?huh|yeah|right|ok(?:ay)?|i see)"
    r"[、。！!？?…ー〜\s]*)+$",
    re.IGNORECASE,
)

# What Whisper writes for silence and noise.
NOISE = ("ご視聴ありがとうございました", "チャンネル登録", "Thank you for watching", "Thanks for watching", "字幕")

_TAIL = re.compile(r"[、。！!…\s]+$")
_FILLER = re.compile(r"(?:えっと|えーと|えーっと|あの|あのー|その|なんか|なんだろう|うーん|まあ|たぶん|多分|ていうか|というか)$")
_OPEN = re.compile(r"(?:けど|けれど|けども|ですが|ますが|んですが|だが|から|ので|のに|たら|なら|とか|って|[はをにもやし])$")
_CLOSED = re.compile(
    r"(?:です|ます|ました|でした|ません|だ|だよ|だね|よ|ね|よね|な|かな|か|たい|ない|ないで|た|った|ください|して|えて|じゃん|でしょ|でしょう|だろ|だろう|わ|ぞ|さ)$"
)


def turn_state(text: str) -> str:
    """ "closed": the utterance reads as finished; "open": the user is likely to go on; "unknown"."""
    if re.search(r"[？?]\s*$", text):
        return "closed"
    body = _TAIL.sub("", text)
    if not body:
        return "unknown"
    if _FILLER.search(body) or _OPEN.search(body):
        return "open"
    if _CLOSED.search(body):
        return "closed"
    return "unknown"
