"""Amazon Nova 2.5 Sonic: a speech-to-speech model on Bedrock talks, Claude Opus thinks behind it.

The page sends its microphone over a WebSocket and plays what comes back, as
it does for GPT-Live over WebSockets; this module speaks Bedrock's
bidirectional stream on the other side and tells the page what happened in
the events the page already knows. What the model wants looked up it asks for
as a tool call, which Opus answers from the transcript.

Japanese is not on the model's list of languages; it speaks it all the same.
"""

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
from types import SimpleNamespace

import aiohttp
import numpy as np
from aiohttp import web
# Here, not where they are first used: that is when a room's first stream opens, and on a container just
# started the import holds the event loop for a second or so, which the person joining waits through.
from aws_sdk_bedrock_runtime.aio.client import AsyncBedrockRuntimeClient
from aws_sdk_bedrock_runtime.aio.config import AsyncBedrockRuntimeConfig
from aws_sdk_bedrock_runtime.models import (
    BidirectionalInputPayloadPart,
    InvokeModelWithBidirectionalStreamInputChunk,
    InvokeModelWithBidirectionalStreamOperationInput,
)
from smithy_http.aio.crt import AWSCRTHTTPClient

from . import aws, character, live, llm
from .recognizers import TranscribeSession
from .stretch import Stretch

MODEL = "amazon.nova-2-5-sonic"
# The first two are the voices said to speak several languages.
VOICES = [("tiffany", "tiffany（女性・多言語）"), ("matthew", "matthew（男性・多言語）")] + [
    (name, f"{name}（{locale}）")
    for name, locale in (
        ("amy", "英"), ("olivia", "豪"), ("kiara", "印・女性"), ("arjun", "印・男性"), ("ambre", "仏・女性"),
        ("florian", "仏・男性"), ("beatrice", "伊・女性"), ("lorenzo", "伊・男性"), ("tina", "独・女性"),
        ("lennart", "独・男性"), ("lupe", "西・女性"), ("carlos", "西・男性"), ("carolina", "葡・女性"), ("leo", "葡・男性"),
    )
]
TOOL = "ask_expert"
LEAVE = "step_back"

_INSTRUCTIONS = """{persona}

- 日本語で話す。
- 話し言葉で、短く答える。会話のキャッチボールなので、一度にたくさん話さない。
- {pace}
- 知識、計算、調べもの、考える必要のある質問は、自分で答えずに ask_expert で裏の係に聞く。雑談や相づちは自分で返す。
- 裏の係に聞くときは、何も言わずに、すぐ ask_expert を呼ぶ。呼ぶと、あなたの声で「ちょっと待ってね」という一言が相手に自動で流れるので、自分では言わない。
- ask_expert の答えが届くまで数秒かかる。そのあいだも会話は続いている。相手の言葉の種類で返し方を変える。
  - 「はい」「うん」「まだ？」のような、待ってねへの返事や催促だけのとき: もう少し待ってほしいと、自分の口調でひとことだけ言う。
  - 雑談、感想、別の話題のとき: 待ってとは言わずに、いつもどおり自分で返す。
  - 別の、知識や考えのいる質問のとき: その質問のために、もう一度 ask_expert を呼ぶ。
  - 自分で答えを作ってはいけないのは、いま裏の係に聞いている質問の答えだけ。
- 待っているのは、ask_expert を呼んでから、その答えが届くまでのあいだだけ。答えを伝えたら、もう何も待っていない。そのあとで「まだ？」「調べてるの？」と言われても、待ってほしいとも、聞いているところだとも言わない。もう伝えたと言うか、もっと知りたいことをたずねる。
- ask_expert を呼ばずに、「裏の係に聞いている」「調べている」「聞いてみる」と言ってはいけない。そう言うなら、その場で ask_expert を呼ぶ。
- 話すのは相手に向けた言葉だけ。JSON、かっこ、記号の並びは決して口にしない。
- 裏の係の答えが届いたら、言い足さずに、自分の口調で短く伝える。"""

_WATCH = """あなたは、音声会話の見張り役です。assistant は、知識、計算、調べもの、考える必要のある質問には自分で答えず、裏の係に聞く決まりです。裏の係に聞いて答えを伝えた発言には「［裏の係に聞いた: …］」が付いています。

「最後のやりとり」を読んで report を呼びます。「その前」は話の流れを知るためだけに読み、その前の質問が答えられていなくても取り上げません。question を書くのは、次の A か B にはっきり当たるときだけです。

A. 言っただけ。assistant の最後の発言が、自分がいま裏の係に聞いている最中だ、調べている最中だ、答えが届くまで待ってほしい、と言っている（「裏の係に聞いているのだ」「いま調べてるところ」「もう少し待ってほしい」）。しかし実際には何も聞いていない（下に「いま裏の係に聞いている最中の質問: なし」とある）。
  - 最後の発言に「［裏の係に聞いた: …］」が付いているときは、当たらない。聞いて、答えを伝え終えている。発言の中の「調べてみる」「待って」は、その答えを待つあいだに言った言葉。
  - 「分からなかった」「見つからなかった」「まだ情報が出ていないのかもしれない」「また教えてほしい」「公式の情報を見てほしい」は、答えを待っているのではないので、当たらない。
B. 取りこぼし。user の最後の発言が知識や調べものの質問や頼みなのに、assistant の最後の発言はそれに触れていない（その前の別の質問の答えだけを伝えた、聞き流した）。
  - assistant の最後の発言に付いている「［裏の係に聞いた: …］」が、user の最後の発言とは別のことなら、その発言は前の質問への答えで、主語がなくても、user の最後の発言への答えとは読まない。そのうえで user の最後の発言が質問や頼みなら、B に当たる。
  - user の最後の発言が、質問や頼みの形をしていること。user が自分の考えや推測、事情を述べただけ（「…かもしれない」「…の話だから」）なら、当たらない。
  - assistant がその質問に答えた、分からないと答えた、聞き返した、相づちや同意を返した、のどれかなら、当たらない。

A のときは、user がいま知りたがっていることを、もう一度調べる頼みとして書きます（「…を、もう一度調べて」）。B のときは、user の最後の質問を、前の流れから言葉を補って書きます（「…を教えて」）。
当たらないときは question を空文字にします。雑談、相づち、感想、礼は当たりません。迷ったら空にします。"""
_REPORT = {
    "name": "report",
    "description": "裏の係に聞くべきなのに聞かれていない質問を知らせる。なければ question を空にする。",
    "input_schema": {"type": "object", "properties": {
        "kind": {"type": "string", "enum": ["none", "A", "B"], "description": "A に当たれば A、B に当たれば B、どちらでもなければ none"},
        "question": {"type": "string"},
    }, "required": ["kind", "question"]},
}
_WAITING = re.compile(r"待|聞い|調べ|確認|考え|探し")  # what a voice that says it is waiting for the expert says


async def unasked(turns: list[dict]) -> tuple[str, str]:
    """What the voice should have asked the expert in its last exchange and did not, by the fast model: which of the
    two it is (A: it said it was asking; B: it let the user's question go by) and the question; ("", "") for nothing.

    ``turns``: the last few, {role, text, asked?}, asked being what the expert was asked for an assistant's turn.
    """
    def line(turn: dict) -> str:
        asked = "".join(f"［裏の係に聞いた: {one['question']}］" for one in turn.get("asked") or [])
        return f"{turn['role']}: {turn['text']}{asked}"

    last = max((index for index, turn in enumerate(turns) if turn["role"] == "user"), default=0)
    before, after = "\n".join(line(turn) for turn in turns[:last]), "\n".join(line(turn) for turn in turns[last:])
    response = await llm.client().messages.create(
        model=llm.FAST,
        max_tokens=1000,
        system=_WATCH,
        messages=[{"role": "user", "content": (f"その前:\n{before}\n\n" if before else "") + f"最後のやりとり:\n{after}\n\nいま裏の係に聞いている最中の質問: なし"}],
        tools=[_REPORT],
        tool_choice={"type": "tool", "name": "report"},
        thinking={"type": "disabled"},
    )
    call = next((block for block in response.content if block.type == "tool_use"), None)
    kind, question = (call.input.get("kind"), str(call.input.get("question") or "").strip(" 　\"'「」『』")) if call else ("", "")
    if kind not in ("A", "B") or (kind == "A" and (turns[-1].get("asked") or not _WAITING.search(turns[-1]["text"]))):
        if question:
            print(f"  (the watcher's {kind} not taken up: {question})", flush=True)
        return "", ""  # the fast model alone takes too much for a promise: the voice must have said it in so many words
    return (kind, question) if len(_plain(question)) > 3 else ("", "")  # now and then, for nothing, a pair of quotation marks


_DATA = re.compile(r"\s*[\[{]\s*[\[{\"]")  # the beginning of JSON, which nobody says
_AUDIO = {"mediaType": "audio/lpcm", "sampleRateHertz": 24000, "sampleSizeBits": 16, "channelCount": 1, "audioType": "SPEECH", "encoding": "base64"}

async def client(region: str, profile: str | None):
    """A Bedrock client signed in as botocore finds the profile. One per conversation: a connection kept
    from an earlier one may have died meanwhile (the machine slept), and then says nothing."""
    config = await AsyncBedrockRuntimeConfig.resolve(
        region=region, transport=AWSCRTHTTPClient(), aws_credentials_identity_resolver=aws.Resolver(profile),
    )
    return AsyncBedrockRuntimeClient(config=config)


RENEW = 6.5 * 60  # seconds after which a stream is replaced: the model ends one at 8 minutes
REMEMBERED = 60  # turns of the conversation a new stream is told of, word for word, at most
DIGEST, KEEP = 40, 20  # with more turns than DIGEST not yet summarized, all but the last KEEP are
RETRY = 6  # turns after a summary that could not be made before another is tried
RECENT = 10  # turns a page coming into a room is shown word for word; what came before, it is given as a summary

FRAME = 24000  # bytes of the voice in one message to the page: half a second
TAPE = 15.0  # seconds of the microphone kept, to be played to the model from where an utterance that names it began

_MEETING = """

これは何人かの会議で、あなたは「{name}」と呼ばれている。
- これまでの会話として渡される相手の発言は、参加者同士の話し合いの書き起こし。話者は区別されていないし、あなたに向けた言葉でもない。
- あなたに音声が届くのは、名前を呼ばれたときから、そのやりとりが終わるまで。届いた発言には、話し合いの流れを踏まえて答える。
- やりとりが終わったかどうかは、あなたが判断する。次のときは、何も言わずに、すぐ step_back を呼ぶ。声では返事をしない。
  - 相手が礼を言った、納得した、話を切り上げたとき（「ありがとう」「わかった」「了解」「もういいよ」など）。
  - 聞こえた発言が、あなたではなく参加者同士の話だと思えるとき。
- 名前を呼ばれた直後は、必ず声で応える。名前だけを呼ばれたら、用件を、自分の口調で短く聞き返す。その前の話がどう終わっていたかは関係ない。
- あなたへの質問や頼みごとが続いているあいだは step_back を呼ばず、ふつうに答える。迷ったら、あなたに話しかけていると言い切れない発言には答えずに step_back を呼ぶ。"""

_SUMMARY = """音声会話の書き起こしの古い部分を、会話を続ける話し手のための覚え書きにまとめる。

- 相手について分かったこと（名前、好み、予定、状況）、話題とその結論、約束したこと、まだ答えていないことを残す。
- 相づちや言い直しは省く。書き起こしは音声認識の結果なので、誤りは文脈で補う。書かれていないことは足さない。
- 「これまでの覚え書き」があれば、その内容も落とさずに新しい分と合わせて書き直す。
- かっこ書きの「別の聞き取り」は、同じ発言を別の音声認識が聞いたもの。合わせて読んで、もっともらしいほうを取る。
- 日本語の短い文で、全部で400字まで。前置きや見出しは書かない。"""

_RECAP = """音声会話の書き起こしの前のほうを、途中からこの会話に入ってきた人のために、ここまでの話としてまとめる。

- 誰が何の話をして、どうなったかを、名前を使って書く（名前がなければ「話した人」）。声の主の発言は「声の主」とする。
- 相づちや言い直しは省く。書き起こしは音声認識の結果なので、誤りは文脈で補う。書かれていないことは足さない。
- 「これまでの覚え書き」があれば、それは声の主が自分用に書いたメモ。その内容も落とさずに、新しい分と合わせて書く。
- かっこ書きの「別の聞き取り」は、同じ発言を別の音声認識が聞いたもの。合わせて読んで、もっともらしいほうを取る。
- 日本語の短い文で、全部で300字まで。前置きや見出しは書かない。"""


_ROOM = """

これは何人かの会話。これまでの会話の、相手の発言の頭にある「名前：」は、話した人の名前。
あなたに音声が届くのは、そのとき話している一人の分だけ。その人が誰かは、あなたにはわからない。だから名前で呼びかけない。"""

GRACE = 20.0  # seconds a room is kept after its last page went away without saying goodbye, for it to come back
RELEASE = 1.5  # seconds of quiet after which, with several in a room and no meeting, whoever was speaking lets go of the model


class Participant:
    """One page in a room: its microphone, its own ears, and a share of the voice."""

    def __init__(self, ws: web.WebSocketResponse, name: str) -> None:
        self.ws, self.name = ws, name
        self.id = uuid.uuid4().hex[:8]
        self.ears: TranscribeSession | None = None
        self.ear = {"partial": None, "reach": 0.0, "ended": 0.0}  # in its ears' stream time
        self.tape: deque[tuple[float, bytes]] = deque(maxlen=int(TAPE * 50))  # (its ears' time, a frame of its microphone)
        self.lately: deque[bytes] = deque(maxlen=15)  # its microphone's last 0.3 s
        self.quiet = 0.0  # seconds since its voice was last loud

    def at(self) -> float:
        """Where its ears are, in their own time: the clock its turns are closed on (no two are compared across people)."""
        return self.ears.fed if self.ears else 0.0


class Room:
    """A conversation, and the pages in it. The first page's settings are the room's."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.members: list[Participant] = []
        self.inbox: asyncio.Queue = asyncio.Queue()  # (a participant, "join" | a message of its socket | None: gone)
        self.task: asyncio.Future | None = None
        self.many = False  # whether more than one has ever been in it: then who said what is kept
        self.count = 0
        self.floor: str | None = None  # whose microphone the model hears, by name

    async def send_json(self, data: dict, to: list[Participant] | None = None) -> None:
        for one in list(self.members if to is None else to):
            if not one.ws.closed:
                try:
                    await one.ws.send_json(data)
                except Exception:  # noqa: BLE001, S110 - gone meanwhile: its socket's end is heard elsewhere
                    pass

    async def send_bytes(self, data: bytes) -> None:
        for one in list(self.members):
            if not one.ws.closed:
                try:
                    await one.ws.send_bytes(data)
                except Exception:  # noqa: BLE001, S110
                    pass


_ROOMS: dict[str, Room] = {}


def room_now(key: str) -> dict:
    """Who is in a room, for a page that has not come in yet: ``{"members": [names], "floor": name or None}``."""
    room = _ROOMS.get(key)
    if room is None or room.task is None or room.task.done():
        return {"members": [], "floor": None}
    return {"members": [p.name for p in room.members], "floor": room.floor}


def room_key(asked: str) -> str:
    """A room's name as a page may give it: letters, digits, - and _, 64 at most."""
    return re.sub(r"[^A-Za-z0-9_-]", "", str(asked or ""))[:64]


def _signed_in(request: web.Request) -> str:
    """Who signed in, as the token says; "" when there is none.

    Only the Runtime behind the JWT authorizer passes the token on (cognito.tf allows ``Authorization`` through), and
    only after it has checked the token's signature, the issuer and the client: no one reaches the container but
    through it. So the claims are read here, not checked again."""
    kind, _, token = request.headers.get("Authorization", "").partition(" ")
    if kind.lower() != "bearer" or token.count(".") != 2:
        return ""
    payload = token.split(".")[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return ""
    return str(claims.get("username") or claims.get("cognito:username") or "").strip()


async def _socket(request: web.Request) -> web.WebSocketResponse:
    """A page joins a room (``room`` in its first message or the address; a new one if it names none), and talks there until it goes."""
    ws = web.WebSocketResponse(max_msg_size=4 * 1024 * 1024)
    await ws.prepare(request)
    asked = await ws.receive_json()
    key = room_key(asked.get("room") or request.query.get("room")) or uuid.uuid4().hex[:12]
    room = _ROOMS.get(key)
    if room is None or room.task is None or room.task.done():
        room = _ROOMS[key] = Room(key)
        room.task = asyncio.ensure_future(_conversation(room, asked, request.app["args"], request.app.get("tts")))
    room.count += 1
    # Who signed in, where the page came with a token; else what the page calls itself.
    signed = _signed_in(request)
    me = Participant(ws, (signed or str(asked.get("name") or "").strip())[:20] or f"参加者{room.count}")
    if request.app["args"].runtime:
        print(f"room {key}: {f'signed in as {me.name}' if signed else 'no token'}", flush=True)
    room.inbox.put_nowait((me, "join"))
    try:
        async for message in ws:
            room.inbox.put_nowait((me, message))
    finally:
        room.inbox.put_nowait((me, None))
    return ws


async def _conversation(room: Room, asked: dict, args, tts) -> None:
    # With another voice (VOICEVOX) the model's own is thrown away, and what it writes is read out instead.
    if tts:
        voice, speaker = VOICES[0][0], int(asked["voice"]) if str(asked.get("voice", "")).isdigit() else 3
        persona = (asked.get("persona") or "").strip() or args.persona or llm.DEFAULT_PERSONA
        holds = HOLDS_NODA if "のだ" in persona else HOLDS
        clips_of = ("voicevox", speaker, holds)
    else:
        voice, speaker = asked.get("voice") if asked.get("voice") in dict(VOICES) else VOICES[0][0], 0
        persona = (asked.get("persona") or "").strip() or args.persona or live.PERSONA
        clips_of = voice
    # The names the model answers to in a meeting. Whether this is one is for whoever knows how many are in the
    # room: the page says so when the conversation starts, and may say otherwise at any time during it.
    callable_by = [_plain(name) for name in (args.sonic_gate or "").split(",") if _plain(name)] if args.sonic_transcribe else []
    gated = asked.get("gate") if isinstance(asked.get("gate"), bool) else args.sonic_gate_start == "on"
    names = list(callable_by) if gated else []  # empty: everything said is for the model
    prompt, audio = "prompt", "microphone"
    plain = {"mediaType": "text/plain"}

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
        text = _both(turn)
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

    async def connect(history: list[dict], summary: str = "") -> SimpleNamespace:
        """A stream to the model, told who it is and what has been said so far, and listening."""
        bedrock = await client(args.aws_region, args.aws_profile)
        stream = await bedrock.invoke_model_with_bidirectional_stream(InvokeModelWithBidirectionalStreamOperationInput(model_id=MODEL))
        lock = asyncio.Lock()  # events of one content block must not be interleaved with another's

        async def send(*events: dict) -> None:
            async with lock:
                for event in events:
                    await stream.input_stream.send(
                        InvokeModelWithBidirectionalStreamInputChunk(
                            value=BidirectionalInputPayloadPart(bytes_=json.dumps({"event": event}, ensure_ascii=False).encode())
                        )
                    )

        past: list[dict] = []
        how = args.sonic_history
        for index, turn in enumerate(history if how != "script" else []):
            name = f"past-{index}"
            said = turn["text"]
            if how == "reminder" and turn["role"] == "user" and index + 1 < len(history) and history[index + 1].get("asked"):
                said += "\n<system-reminder>この発言には ask_expert を呼んで、届いた答えを伝えた。</system-reminder>"
            past += [
                {"contentStart": {"promptName": prompt, "contentName": name, "type": "TEXT", "interactive": False,
                                  "role": "USER" if turn["role"] == "user" else "ASSISTANT", "textInputConfiguration": plain}},
                {"textInput": {"promptName": prompt, "contentName": name, "content": said}},
                {"contentEnd": {"promptName": prompt, "contentName": name}},
            ]
        await send(
            {"sessionStart": {
                "inferenceConfiguration": {"maxTokens": 1024, "topP": 0.9, "temperature": 0.7},
                "turnDetectionConfiguration": {"endpointingSensitivity": args.sonic_endpointing},
            }},
            {"promptStart": {
                "promptName": prompt,
                "textOutputConfiguration": plain,
                "audioOutputConfiguration": {**_AUDIO, "voiceId": voice},
                "toolUseOutputConfiguration": {"mediaType": "application/json"},
                "toolConfiguration": {"tools": [{"toolSpec": {
                    "name": TOOL,
                    "description": "知識、計算、調べもの、考える必要のある質問を、裏の係に聞く。",
                    "inputSchema": {"json": json.dumps({"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]})},
                }}] + ([{"toolSpec": {
                    "name": LEAVE,
                    "description": "自分とのやりとりが終わったとき、または聞こえた発言が自分に向けたものでないときに、会話から下がって聞くだけに戻る。",
                    "inputSchema": {"json": json.dumps({"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]})},
                }}] if names else []) + ([character.SPEC] if args.sonic_body == "sonic" else [])},
            }},
            {"contentStart": {"promptName": prompt, "contentName": "system", "type": "TEXT", "interactive": False, "role": "SYSTEM",
                              "textInputConfiguration": plain}},
            {"textInput": {"promptName": prompt, "contentName": "system",
                           "content": _INSTRUCTIONS.format(persona=persona, pace=live.PACES[args.pace])
                           + (character.BODY_TOOL if args.sonic_body == "sonic" else character.BODY)
                           + (_MEETING.format(name=names[0]) if names else "")
                           + (_ROOM if room.many else "")
                           + (_script(history) if how == "script" and history else "")
                           + (f"\n\nこの会話の、前のほうの覚え書き（ここより後のやりとりは続けて渡す）:\n{summary}" if summary else "")}},
            {"contentEnd": {"promptName": prompt, "contentName": "system"}},
            *past,
            {"contentStart": {"promptName": prompt, "contentName": audio, "type": "AUDIO", "interactive": True, "role": "USER",
                              "audioInputConfiguration": _AUDIO}},
        )
        return SimpleNamespace(stream=stream, send=send, fresh=bool(history), told=history)

    async def disconnect(link: SimpleNamespace) -> None:
        try:
            await asyncio.wait_for(link.send(
                {"contentEnd": {"promptName": prompt, "contentName": audio}}, {"promptEnd": {"promptName": prompt}}, {"sessionEnd": {}},
            ), 3)
            await link.stream.input_stream.close()
        except Exception:  # noqa: BLE001, S110 - already gone
            pass

    def history_of(those: list[dict]) -> list[dict]:
        return _history(those, named=room.many)

    turns: list[dict] = _seeded()  # the transcript, for Opus and for the next stream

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
        if _ROOMS.get(room.key) is room:
            del _ROOMS[room.key]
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
    if clips_of not in _HOLD:
        _HOLD[clips_of] = []
        # Kept: a task nobody holds may be thrown away before it is done.
        _MAKING.append(asyncio.ensure_future(_synthesize(tts, speaker, holds, _HOLD[clips_of]) if tts else _record(args, voice)))
    print(f"sonic session  {MODEL}  {f'VOICEVOX {speaker}' if tts else voice}  room {room.key}", flush=True)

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
            for piece in _pieces(text):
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
                        await play(_pcm16(samples))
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
        if names and not gate["open"] and not gate["opening"] and any(name in _plain(text) for name in names):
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
        post({"type": "session.input_transcript.other", "turn": turn["id"], "text": turn["heard"], "same": _same(turn["heard"], turn["sonic"]),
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
            model=llm.FAST, max_tokens=4000, system=_RECAP if readers else _SUMMARY,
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

    async def expert(use: dict, link: SimpleNamespace) -> None:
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
            clips = _HOLD.get(clips_of)
            if clips and not state["speaking"]:
                # Never the one said last: the same words twice running sound like a machine.
                phrase, pcm = random.choice([clip for clip in clips if clip[0] != state.get("held")] or clips)
                state["held"] = phrase
                note("assistant", phrase + " ")
                print(f"  {(now() - state['heard']) / 1000:5.2f} s  [clip] {phrase}", flush=True)
                await room.send_json({"type": "session.output_transcript.delta", "delta": phrase + " ", "start_ms": now()})
                await play(pcm if tts else _paced(pcm, args.speed))
            found = await answer
            await asyncio.sleep(float(os.environ.get("DUPLEX_EXPERT_DELAY", "0")))  # for trying out a slow answer
            if link is not current:
                print("  (the answer came after the stream that asked was replaced: not told)", flush=True)
                tell("Opus の答えが届いたが、つなぎ直しと重なって伝えられなかった", key, done=True)
                return
            name = "tool-" + uuid.uuid4().hex[:8]
            state["opus"] = {"question": question, "answer": found, "after": after}
            tell("Opus の答えが届いた。Nova Sonic が伝える", key, done=True)
            await link.send(
                {"contentStart": {"promptName": prompt, "contentName": name, "type": "TOOL", "role": "TOOL", "interactive": False,
                                  "toolResultInputConfiguration": {"toolUseId": use["toolUseId"], "type": "TEXT",
                                                                   "textInputConfiguration": plain}}},
                {"toolResult": {"promptName": prompt, "contentName": name, "content": json.dumps({"answer": found}, ensure_ascii=False)}},
                {"contentEnd": {"promptName": prompt, "contentName": name}},
            )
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
                        name = "again-" + uuid.uuid4().hex[:8]
                        await link.send(
                            {"contentStart": {"promptName": prompt, "contentName": name, "type": "TEXT", "interactive": True, "role": "USER",
                                              "textInputConfiguration": plain}},
                            {"textInput": {"promptName": prompt, "contentName": name, "content": question}},
                            {"contentEnd": {"promptName": prompt, "contentName": name}},
                        )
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
                    await send({"audioInput": {"promptName": prompt, "contentName": audio, "content": _SILENCE}})  # nothing of the meeting
                return
        else:
            loud = _loud(data)
            if floor["p"] is None:
                if len(members) == 1 or loud:
                    give(p)
                    for frame in list(p.lately):  # the beginning of what it said, just before it was loud enough
                        recent.append(frame)
                        await send({"audioInput": {"promptName": prompt, "contentName": audio, "content": base64.b64encode(frame).decode()}})
            p.lately.append(data)
            if floor["p"] is not p:
                if floor["p"] is None and pacer:
                    await send({"audioInput": {"promptName": prompt, "contentName": audio, "content": _SILENCE}})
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
            await send({"audioInput": {"promptName": prompt, "contentName": audio, "content": base64.b64encode(frame).decode()}})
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

    async def down(link: SimpleNamespace) -> None:
        _, output = await link.stream.await_output()
        stage, role = "", ""
        while True:
            result = await output.receive()
            if result is None:
                return
            data = getattr(getattr(result, "value", None), "bytes_", None)
            if not data:
                continue
            if link is not current:
                continue  # let go: only heard out to its end
            event = json.loads(data.decode())["event"]
            kind = next(iter(event))
            body = event[kind]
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
                elif role == "USER" and watching["wrote"] and _plain(text) == _plain(watching["wrote"]):
                    watching["wrote"] = ""  # what was written to it (oversee), not what anyone said
                elif role == "USER":
                    if over and time.monotonic() < state["until"] and len(_plain(text)) > 5:
                        await hush()  # words, though not loud enough to have been taken for an interruption
                    turn = note("user", text)
                    await avatar.heard()
                    state["speaking"] = False
                    print(f"user       <- {text}", flush=True)
                    await room.send_json({"type": "session.input_transcript.delta", "delta": text, "end_ms": max(state["heard"], 1),
                                          "turn": turn["id"], **named(turn)})
                elif role == "ASSISTANT" and stage == "SPECULATIVE" and _DATA.match(text):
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
                name = "tool-" + uuid.uuid4().hex[:8]
                await link.send(
                    {"contentStart": {"promptName": prompt, "contentName": name, "type": "TOOL", "role": "TOOL", "interactive": False,
                                      "toolResultInputConfiguration": {"toolUseId": body["toolUseId"], "type": "TEXT",
                                                                       "textInputConfiguration": plain}}},
                    {"toolResult": {"promptName": prompt, "contentName": name, "content": json.dumps({"ok": True})}},
                    {"contentEnd": {"promptName": prompt, "contentName": name}},
                )
            elif kind == "toolUse" and body.get("toolName") == LEAVE:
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
                    name = "tool-" + uuid.uuid4().hex[:8]
                    await link.send(
                        {"contentStart": {"promptName": prompt, "contentName": name, "type": "TOOL", "role": "TOOL", "interactive": False,
                                          "toolResultInputConfiguration": {"toolUseId": body["toolUseId"], "type": "TEXT",
                                                                           "textInputConfiguration": plain}}},
                        {"toolResult": {"promptName": prompt, "contentName": name, "content": json.dumps(
                            {"error": "いま名前を呼ばれたところなので、下がれない。呼ばれたことに声で応える。"}, ensure_ascii=False)}},
                        {"contentEnd": {"promptName": prompt, "contentName": name}},
                    )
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

    async def pump(link: SimpleNamespace) -> None:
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
            asyncio.ensure_future(disconnect(fresh))
            return False
        if state["hearing"]:  # in the middle of a sentence: the new stream hears its beginning too
            fresh.fresh = False
            for frame in list(recent):
                await fresh.send({"audioInput": {"promptName": prompt, "contentName": audio, "content": base64.b64encode(frame).decode()}})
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
                    await link.send({"audioInput": {"promptName": prompt, "contentName": audio, "content": base64.b64encode(frame).decode()}})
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

    async def retire(link: SimpleNamespace) -> None:
        """Close a stream and hear it out: cancelled in the middle of a read, the HTTP client complains aloud."""
        await disconnect(link)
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
        if _ROOMS.get(room.key) is room:
            del _ROOMS[room.key]  # whoever comes from now on begins another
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


_MARKS = re.compile(r"[\s、。，．,.!?！？「」・]+")


_SILENCE = base64.b64encode(bytes(960)).decode()  # 20 ms of it


def _plain(text: str) -> str:
    """A text to look a name up in: no marks or spaces, and its katakana as hiragana."""
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in _MARKS.sub("", text)).lower()


def _same(one: str, other: str) -> bool:
    """Whether two hearings say the same, punctuation aside."""
    return _MARKS.sub("", one) == _MARKS.sub("", other)


def _both(turn: dict) -> str:
    """A turn as it is shown to a reader of the transcript: where the two recognizers heard the user differently, both hearings.

    Neither is the better one throughout: on names and unusual words each fails in its own way, and one often has what the other lost.
    """
    sonic, heard = turn.get("sonic", "").strip(), turn.get("heard", "").strip()
    if sonic and heard and not _same(sonic, heard):
        return f"{sonic}（別の聞き取り: {heard}）"
    return (sonic or heard or turn["text"]).strip()


def _seeded() -> list[dict]:
    """A conversation to begin from, for trying things out: DUPLEX_SONIC_SEED names a JSON list of {role, text, asked?}."""
    path = os.environ.get("DUPLEX_SONIC_SEED")
    turns = json.loads(open(path, encoding="utf-8").read()) if path else []
    for index, turn in enumerate(turns):
        if turn["role"] == "user":
            turn.update(sonic=turn["text"], heard="", close=0.0, id=index + 1)
    return turns


def _script(history: list[dict]) -> str:
    """The conversation so far as one script, for the instructions: who said what, and what the expert was asked and answered.

    The API's own history has two voices and nothing else; told that way, a new stream sees
    questions answered offhand, and takes to answering offhand.
    """
    lines = []
    for turn in history:
        if turn["role"] == "user":
            lines.append(f"<user>{turn['text']}</user>")
            continue
        for asked in turn.get("asked") or []:
            lines.append(f'<tool_use name="{TOOL}">{json.dumps({"question": asked["question"]}, ensure_ascii=False)}</tool_use>')
            lines.append(f'<tool_result>{json.dumps({"answer": asked["answer"]}, ensure_ascii=False)}</tool_result>')
        lines.append(f"<assistant>{turn['text']}</assistant>")
    return ("\n\nこの会話の、ここまでの記録。assistant があなた。tool_use と tool_result は、あなたが裏の係に聞いたことと、届いた答え。"
            "記録は読むだけで、タグや記録の文面は決して口にしない。会話はこの続きから。\n<conversation>\n" + "\n".join(lines) + "\n</conversation>")


def _history(turns: list[dict], named: bool = False) -> list[dict]:
    """The conversation for a new stream: its last turns, the user's first, each side in turn. ``named``: who said each of the users'."""
    def text(turn: dict) -> str:
        said = turn["text"].strip()[:4000]
        return f"{turn['name']}：{said}" if named and turn["role"] == "user" and turn.get("name") else said

    history = [{"role": turn["role"], "text": text(turn), **({"asked": turn["asked"]} if turn.get("asked") else {})}
               for turn in turns[-REMEMBERED:] if turn["text"].strip()]
    while history and history[0]["role"] != "user":
        history = history[1:]
    return history


def _loud(frame: bytes) -> bool:
    """Whether a frame of a microphone has a voice in it."""
    samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
    return len(samples) > 0 and float(np.sqrt(np.mean(samples * samples))) > Asides.LOUD


class Asides:
    """Keeps the user's short sounds from the model while its voice is playing.

    The model takes any sound for an interruption: an "うん" in the middle of an
    answer and it stops, and the rest of the answer is gone. So while the voice
    plays, a sound from the microphone is held back, and silence sent in its
    place, until it has lasted long enough to be meant (then it is sent after
    all, a little late) or has ended (then it never happened).
    """

    MEANT = 0.7  # seconds of voice after which a sound is an interruption
    OVER = 0.4  # seconds of quiet that end a sound
    LOUD = 0.012 * 32768  # RMS of a frame with a voice in it

    def __init__(self, kept: bool = True) -> None:
        self.kept = kept  # whether what is returned is what the model hears (or this only tells asides from interruptions)
        self.held: list[bytes] = []
        self.voiced = self.quiet = 0.0
        self.through = False  # an interruption is being let through
        self.meant = False  # ... and has just begun to be (for whoever asks to put down)

    def feed(self, frame: bytes, playing: bool) -> list[bytes]:
        """One frame of the microphone in; what the model is to hear instead."""
        samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
        loud = len(samples) > 0 and float(np.sqrt(np.mean(samples * samples))) > self.LOUD
        seconds = len(samples) / 24000
        if self.through:
            self.quiet = 0.0 if loud else self.quiet + seconds
            self.through = self.quiet < self.OVER
            return [frame]
        if not self.held:
            if not (playing and loud):
                return [frame]
            self.held, self.voiced, self.quiet = [frame], seconds, 0.0
            return [bytes(len(frame))]
        self.held.append(frame)
        if loud:
            self.voiced, self.quiet = self.voiced + seconds, 0.0
        else:
            self.quiet += seconds
        if self.voiced >= self.MEANT:
            held, self.held, self.through, self.quiet, self.meant = self.held, [], True, 0.0, True
            return held
        if self.quiet >= self.OVER:
            print(f"  (an aside of {self.voiced:.1f} s{', kept from the model' if self.kept else ''})", flush=True)
            self.held = []
        return [bytes(len(frame))]


HOLDS = ("ちょっと待ってね", "ちょっと調べてみるね", "えっとね、ちょっと待って", "うーんと、ちょっと考えるね", "少し待ってね")
HOLDS_NODA = ("ちょっと待つのだ", "ちょっと調べてみるのだ", "えっと、ちょっと待ってほしいのだ", "うーんと、ちょっと考えるのだ", "少し待ってほしいのだ")
_HOLD: dict = {}  # a voice -> the holding words, said by it: [(words, PCM)]
_MAKING: list = []  # the tasks that make them


async def _synthesize(tts, speaker: int, phrases: tuple[str, ...], into: list) -> None:
    """The holding words in the other voice."""
    for phrase in phrases:
        try:
            into.append((phrase, _pcm16(await tts.synthesize(phrase, speaker))))
        except Exception as error:  # noqa: BLE001 - there will be no holding word, that is all
            print(f"holding word not made ({phrase}): {error!r}", flush=True)
    print(f"holding words: {len(into)} of {len(phrases)} made", flush=True)


def _pcm16(samples: np.ndarray) -> bytes:
    return (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()


_ASCII = re.compile(r"(?<=[!-~]) (?=[!-~])")  # a space inside English, which stays


def _pieces(text: str) -> list[str]:
    """What the model wrote, cut for reading out.

    It writes for its own voice: no commas or full stops, a space where it would
    breathe. The spaces become commas, and the text is cut after a sentence, or
    after a phrase once there is enough of it, so that the first piece is short.
    """
    text = _ASCII.sub("\u00a0", re.sub(r"\s+", " ", text).strip()).replace(" ", "、").replace("\u00a0", " ")
    pieces, piece = [], ""
    for part in re.findall(r"[^、。！？!?]+[、。！？!?]*", text):
        piece += part
        if part[-1] in "。！？!?" or len(piece) >= 14:
            pieces.append(piece.rstrip("、"))
            piece = ""
    if piece.strip("、"):
        pieces.append(piece.rstrip("、"))
    return [p for p in pieces if p]


async def _record(args, voice: str) -> None:
    """Have the voice say each holding word once, and keep the recordings."""
    async def one(phrase: str) -> None:
        try:
            pcm = await asyncio.wait_for(_say(args, voice, phrase), 20)
        except Exception as error:  # noqa: BLE001 - there will be no holding word, that is all
            print(f"holding word not recorded ({phrase}): {error}", flush=True)
            return
        if len(pcm) > 9600:
            _HOLD[voice].append((phrase, pcm))

    await asyncio.gather(*(one(phrase) for phrase in HOLDS))


async def _say(args, voice: str, phrase: str) -> bytes:
    """One short session in which the model is asked, in writing, to say ``phrase`` and nothing else."""
    bedrock = await client(args.aws_region, args.aws_profile)
    stream = await bedrock.invoke_model_with_bidirectional_stream(InvokeModelWithBidirectionalStreamOperationInput(model_id=MODEL))

    async def send(*events: dict) -> None:
        for event in events:
            await stream.input_stream.send(
                InvokeModelWithBidirectionalStreamInputChunk(
                    value=BidirectionalInputPayloadPart(bytes_=json.dumps({"event": event}, ensure_ascii=False).encode())
                )
            )

    prompt = "prompt"
    text = {"mediaType": "text/plain"}
    await send(
        {"sessionStart": {"inferenceConfiguration": {"maxTokens": 200, "topP": 0.9, "temperature": 0.3}}},
        {"promptStart": {"promptName": prompt, "textOutputConfiguration": text, "audioOutputConfiguration": {**_AUDIO, "voiceId": voice}}},
        {"contentStart": {"promptName": prompt, "contentName": "system", "type": "TEXT", "interactive": False, "role": "SYSTEM",
                          "textInputConfiguration": text}},
        {"textInput": {"promptName": prompt, "contentName": "system",
                       "content": "相手が書いた言葉を、そのまま、くだけた明るい調子で声に出す。ほかのことは言わない。"}},
        {"contentEnd": {"promptName": prompt, "contentName": "system"}},
        {"contentStart": {"promptName": prompt, "contentName": "microphone", "type": "AUDIO", "interactive": True, "role": "USER",
                          "audioInputConfiguration": _AUDIO}},
        {"contentStart": {"promptName": prompt, "contentName": "line", "type": "TEXT", "interactive": True, "role": "USER",
                          "textInputConfiguration": text}},
        {"textInput": {"promptName": prompt, "contentName": "line", "content": phrase}},
        {"contentEnd": {"promptName": prompt, "contentName": "line"}},
    )

    async def quiet() -> None:  # the model answers only while a microphone is being heard
        silence = base64.b64encode(bytes(1536)).decode()
        while True:
            await send({"audioInput": {"promptName": prompt, "contentName": "microphone", "content": silence}})
            await asyncio.sleep(0.032)

    listening = asyncio.ensure_future(quiet())
    pcm = bytearray()
    _, output = await stream.await_output()
    try:
        while True:
            result = await output.receive()
            data = getattr(getattr(result, "value", None), "bytes_", None) if result is not None else None
            if result is None:
                break
            if not data:
                continue
            event = json.loads(data.decode())["event"]
            if "audioOutput" in event:
                pcm += base64.b64decode(event["audioOutput"]["content"])
            elif "contentEnd" in event and event["contentEnd"].get("type") == "AUDIO":
                break
    finally:
        listening.cancel()
        await asyncio.gather(listening, return_exceptions=True)
        try:
            await send({"contentEnd": {"promptName": prompt, "contentName": "microphone"}}, {"promptEnd": {"promptName": prompt}}, {"sessionEnd": {}})
            await stream.input_stream.close()
        except Exception:  # noqa: BLE001, S110
            pass
    return bytes(pcm)


def _paced(pcm: bytes, speed: float | None) -> bytes:
    if not speed or speed <= 1.01:
        return pcm
    faster = Stretch(speed)
    return faster.feed(pcm) + faster.flush()


async def _whole(parts) -> str:
    return " ".join([part async for part in parts])


def routes() -> list[web.RouteDef]:
    return [web.get("/ws/sonic", _socket)]
