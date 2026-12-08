"""The two Claude models of a conversation.

The fast one (Claude Haiku 5.5, thinking off) answers almost everything and is
called again and again on guesses of what the user said. When a question needs
more than a quick answer it says a bridging phrase and ends with ``[[OPUS]]``:
the deep one (Claude Opus 5.5) then writes the answer proper.

Credentials come from the environment: ``ANTHROPIC_API_KEY`` or an
``ant auth login`` profile; on AWS, Workload Identity Federation (``federate``).
"""

from __future__ import annotations

import datetime
import re
from collections.abc import AsyncIterator
from typing import Any

import anthropic

FAST = "claude-haiku-5-5"
DEEP = "claude-opus-5-5"
# Through Bedrock (Tokyo): the newest ones the account this was tried on may call.
BEDROCK_FAST = "jp.anthropic.claude-haiku-4-5-20251001-v1:0"
BEDROCK_DEEP = "global.anthropic.claude-opus-4-6-v1"
# A request the model's safety classifiers decline is answered by another model.
FALLBACK: dict = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
HANDOFF = "[[OPUS]]"
DEFAULT_PERSONA = "あなたはずんだもんです。語尾に「のだ」を付けて話します。"
PLAIN_PERSONA = "あなたは気さくな話し相手です。くだけた口調で話します。"

_BASE = """あなたは音声で会話しています。あなたの言葉はそのまま音声合成で読み上げられます。

{persona}

話し方:
- 話し言葉で、短く答える。会話のキャッチボールなので、一度にたくさん話さない。
- 補足、言い換え、まとめは付けない。聞かれたことだけに答える。
- 毎回質問で返さない。質問を返すのは、自然なときだけにする。
- 相手の発言は音声認識の結果なので、多少の誤りは文脈で補う。
- 絵文字、記号、箇条書き、かっこ書きは使わない。話者名も付けない。

現在の日時: {now}"""

_FAST = """

長さ: 1文。長くても2文で、合わせて40字程度まで。

雑談や、すぐ答えられる質問には、そのまま答えてください。
正確な知識や計算が要る質問、込み入った相談、じっくり考えるべき質問には、すぐには答えないでください。その場合は短いつなぎの一言だけを言うか、何も言わずに、最後に {handoff} と書いてください。{handoff} は「時間をかけて考える」という合図で、相手には聞こえません。合図のあと、あなたはじっくり考えてから続きを答えることになります。

つなぎの一言は、考え始めた人が口にするただの一言です。考える仕組みについては一切話さないでください。「モデル」「任せる」「引き継ぐ」「詳しい人」「別の」といった言葉や、なぜ時間がかかるのかの説明は言ってはいけません。"""

# How to bridge to the deep model, when the reply has not begun yet ...
_BRIDGE = """

つなぎの一言は、その場で人が自然に口にするものを選んでください。毎回同じにしないこと。
- 少し考えれば答えられそうな質問: 「えーと、」「うーん、」「そうだなあ、」のような、考えている声だけ。
- 時間がかかりそうな計算や込み入った相談: 「ちょっと考えるね。」「ちょっと待ってね。」のように、待ってもらうことを伝える。
- 相手が悩みを打ち明けたとき: 「うーん、そうだなあ。」のように、受け止めてから考える様子を見せる。
- 何も言わない: {handoff} だけを書く。黙って少し考えるほうが自然なときは、これを選ぶ。"""

# ... and when its first word was already said.
_BEGUN = """

あなたの返答の出だし「{begun}」は、もう声になって相手に聞こえています（相手の言葉から機械的に選ばれた一言です）。
返答は必ず「{begun}」から書き始め、そのまま一息の自然な発話になるように続けてください。「{begun}」で受けや考える声はもう済んでいるので、そのあとは中身に進みます。
例: 「そうだなあ、北岳だったと思うよ。」「あー、そっか、それは疲れるよね。」「へえ、どんな本を読んだの？」
「{begun}」が相手の話に少し合っていないと思っても、言い直したり打ち消したりせず、そこから自然につながる言葉を選びます。

時間をかけて考えるときは、「{begun}」のすぐあとに {handoff} と書くか、「{begun}ちょっと考えるね。」のように待ってもらう一言を続けてから {handoff} と書いてください。"""

_BEGUN_ANY = """

あなたの返答の出だし「{begun}」は、もう声になって相手に聞こえています。相手の話を聞く前から決まっていた、意味のない一声です。
返答は必ず「{begun}」から書き始め、そのまま一息の自然な発話になるように続けてください。
「{begun}」のあとには、相手の話に合った受けの一言（「へえ、」「そうなんだ、」「いいね、」「そっか、」「えっと、」など）を続けてから中身に入っても、すぐ中身に入ってもかまいません。話の流れに合うほうを選びます。
例: 「あー、そうなんだ、どんな本を読んだの？」「あー、北岳だったと思うよ。」「んー、そっか、それは疲れるよね。」

時間をかけて考えるときは、「{begun}」のすぐあとに {handoff} と書くか、「{begun}ちょっと考えるね。」のように待ってもらう一言を続けてから {handoff} と書いてください。"""

_OPENER = """

相手はまだ話している途中かもしれません。ここまでの話を受ける最初の一言だけを言ってください。
- 8字以内。読点か句点で終える。
- 相手の話の調子に合わせる。質問されていそうなら「えっと、」「そうだなあ、」、出来事や気持ちの話なら「へえ、」「あー、そっか。」「いいね、」など。
- 内容には踏み込まない。答えや意見や質問はまだ言わない。
- 一言だけを出力する。"""

_DEEP = """

長さ: 1〜2文。結論だけを言う。理由や詳しい説明は、聞かれたら次の番で話す。

あなたは直前に「{bridge}」と言って、考える時間をもらいました。その一言は繰り返さず、続きとして答えてください。"""

_DEEP_AFTER = """

長さ: 1〜2文。結論だけを言う。理由や詳しい説明は、聞かれたら次の番で話す。

あなたは直前に、相づちと、相手の話を受ける短い一言（「そうなんだ、」「えっと、」のような）を言い終えています。受けの言葉や前置きはもう重ねず、中身から話し始めてください。"""

_REACTION = """

相手の話を受ける一言だけを書いてください。中身はそのあと別に話すので、ここでは書きません。{begun}
- 8字以内。読点で終える。
- 話の流れに合う一言にする。出来事や気持ちの話なら「そうなんだ、」「へえ、」「いいね、」「そっか、」「わかる、」、質問されたら「えっと、」「そうだなあ、」、頼まれたら「いいよ、」など。
- 答えや意見や質問はまだ言わない。
- 一言だけを出力する。"""

_DEEP_SILENT = """

長さ: 1〜2文。結論だけを言う。理由や詳しい説明は、聞かれたら次の番で話す。

あなたは少し黙って考えていました。前置きなしで答えてください。"""

_client: anthropic.AsyncAnthropic | None = None


def client() -> anthropic.AsyncAnthropic:
    """One client for the process: its connection stays open between replies."""
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(timeout=30.0)
    return _client


async def close() -> None:
    """The process's client, if one was made, is closed: as the server stops."""
    global _client
    made, _client = _client, None
    if made is not None:
        await made.close()


def federate(region: str, profile: str | None) -> None:
    """Anthropic's API with no key, by Workload Identity Federation: AWS STS signs a short-lived token saying which
    role this is, and the SDK trades it for an Anthropic token, again before each runs out. The rule, organization,
    service account and workspace it is traded under come from the Claude Console (ANTHROPIC_FEDERATION_RULE_ID,
    ANTHROPIC_ORGANIZATION_ID, ANTHROPIC_SERVICE_ACCOUNT_ID, ANTHROPIC_WORKSPACE_ID)."""
    global _client
    import os

    from anthropic import WorkloadIdentityCredentials

    from . import aws

    sts = aws.session(profile).client("sts", region_name=region)

    def signed() -> str:  # a new one each time: one with a jti is taken only once
        return sts.get_web_identity_token(
            Audience=["https://api.anthropic.com"],
            SigningAlgorithm="RS256",
            DurationSeconds=900,
        )["WebIdentityToken"]

    _client = anthropic.AsyncAnthropic(
        timeout=30.0,
        credentials=WorkloadIdentityCredentials(
            identity_token_provider=signed,
            federation_rule_id=os.environ["ANTHROPIC_FEDERATION_RULE_ID"],
            organization_id=os.environ["ANTHROPIC_ORGANIZATION_ID"],
            service_account_id=os.environ.get("ANTHROPIC_SERVICE_ACCOUNT_ID") or None,
            workspace_id=os.environ.get("ANTHROPIC_WORKSPACE_ID") or None,
        ),
    )


def bedrock(region: str, profile: str | None, deep: str | None = None, fast: str | None = None) -> None:
    """Claude through Amazon Bedrock from here on: signed as the AWS account, and named as Bedrock names its models."""
    global _client, FAST, DEEP
    # Not a subclass of the other, but it has the same messages, and nothing else of it is used.
    _client = anthropic.AsyncAnthropicBedrock(aws_region=region, aws_profile=profile, timeout=30.0)  # type: ignore[assignment]
    FAST, DEEP = fast or BEDROCK_FAST, deep or BEDROCK_DEEP
    FALLBACK.clear()  # Anthropic's own; Bedrock does not take it


async def warm() -> None:
    """Ask the fast model for one token, streamed and not: what the SDK does the first time (the types it checks
    the events against, and through Bedrock the shape of its stream) is then done before anyone is talking.
    On a container just started that held the event loop for over half a second, as Opus's first answer came in."""
    asked: dict[str, Any] = {"model": FAST, "max_tokens": 1, "messages": [{"role": "user", "content": "はい"}]}
    async with client().beta.messages.stream(**asked) as stream:
        async for _ in stream.text_stream:
            pass
        await stream.get_final_message()
    await client().messages.create(**asked)


def base_prompt(persona: str) -> str:
    """The part of the system prompt both models share; made once per conversation."""
    return _BASE.format(persona=persona.strip() or DEFAULT_PERSONA, now=now())


def now() -> str:
    """The date and time, as the prompts say it."""
    at = datetime.datetime.now().astimezone()
    weekday = "月火水木金土日"[at.weekday()]
    return f"{at.year}年{at.month}月{at.day}日（{weekday}） {at.hour}時{at.minute:02d}分ごろ"


def _turns(messages: list[dict[str, str]]) -> list[Any]:  # the SDK has a type for a message, and another for one in beta
    turns = list(messages)
    while turns and turns[0]["role"] != "user":  # the history window may open on a reply
        turns = turns[1:]
    return turns


async def opener(base: str, messages: list[dict[str, str]], prompt: str = "") -> str:
    """The first word of a reply to an utterance that may not be over; "" when the model wrote none."""
    text = ""
    async with client().messages.stream(
        model=FAST,
        max_tokens=200,
        system=base + (prompt or _OPENER),
        messages=_turns(messages),
        thinking={"type": "disabled"},
        output_config={"effort": "low"},
    ) as stream:
        async for delta in stream.text_stream:
            text += delta
            cut = re.search(r"[、。！？!?,.\n]", text.lstrip("「 \n")[1:])
            if cut:  # the first phrase is all that is wanted, whatever else is on its way
                text = text.lstrip("「 \n")[: cut.end() + 1]
                break
    text = text.strip().strip("「」\"'")
    return text if 0 < len(text) <= 10 and HANDOFF[:2] not in text else ""


async def reaction(base: str, messages: list[dict[str, str]], begun: str) -> str:
    """The word that takes what the user said, before the deep model's answer; "" when the model wrote none."""
    heard = f"あなたはすでに「{begun}」と声を出しています。その続きとして自然な一言にします。" if begun else ""
    return await opener(base, messages, _REACTION.format(begun=heard))


async def fast(base: str, messages: list[dict[str, str]], begun: str = "", neutral: bool = False) -> AsyncIterator[str]:
    """Text deltas of the fast model's reply, which goes on from ``begun``; it may end with ``HANDOFF``.

    ``neutral``: ``begun`` says nothing about what the user said, so the reply may still react to it.
    """
    async with client().messages.stream(
        model=FAST,
        max_tokens=2000,
        system=base + _FAST.format(handoff=HANDOFF) + ((_BEGUN_ANY if neutral else _BEGUN) if begun else _BRIDGE).format(begun=begun, handoff=HANDOFF),
        messages=_turns(messages),
        thinking={"type": "disabled"},  # the user is waiting for a voice
        output_config={"effort": "low"},
    ) as stream:
        async for text in _after(stream.text_stream, begun):
            yield text


async def _after(deltas: AsyncIterator[str], begun: str) -> AsyncIterator[str]:
    """``deltas`` without ``begun`` at their start: the model writes it, the user has heard it already."""
    target = _MARKS.sub("", begun)
    held: str | None = ""
    async for delta in deltas:
        if held is None:
            yield delta
            continue
        held += delta
        matched = 0
        for at, char in enumerate(held):
            if _MARKS.fullmatch(char):
                continue
            if matched == len(target):  # past the opener and its commas: the reply proper
                yield held[at:]
                held = None
                break
            if char != target[matched]:  # it began some other way: all of it is said
                yield held
                held = None
                break
            matched += 1
    if held and _MARKS.sub("", held) != target:
        yield held


_MARKS = re.compile(r"[、。！？!?…ー〜\s「」]")


async def deep(base: str, messages: list[dict[str, str]], bridge: str, reacted: bool = False) -> AsyncIterator[str]:
    """Text deltas of the deep model's answer, after the fast model said ``bridge``.

    ``reacted``: a word that takes what the user said is being said meanwhile, whatever it is.
    """
    async with client().beta.messages.stream(
        model=DEEP,
        max_tokens=4000,  # thinking counts toward it; the prompt sets the reply's length
        system=base + (_DEEP_AFTER if reacted else _DEEP.format(bridge=bridge) if bridge else _DEEP_SILENT),
        messages=_turns(messages),
        output_config={"effort": "low"},
        **FALLBACK,
    ) as stream:
        async for text in stream.text_stream:
            yield text
        final = await stream.get_final_message()
    if final.stop_reason == "refusal":
        raise RuntimeError("Claude declined to answer")


async def without_handoff(deltas: AsyncIterator[str], found: list[bool]) -> AsyncIterator[str]:
    """``deltas`` without the ``HANDOFF`` mark; ``found`` gets a True appended when it was there."""
    held = ""
    async for delta in deltas:
        held += delta
        if HANDOFF in held:
            found.append(True)
            held = held.replace(HANDOFF, "")
        # Keep back what may be the start of the mark.
        keep = next((n for n in range(min(len(HANDOFF) - 1, len(held)), 0, -1) if HANDOFF.startswith(held[-n:])), 0)
        if len(held) > keep:
            yield held[: len(held) - keep]
            held = held[len(held) - keep :]
    if held and held != HANDOFF[: len(held)]:
        yield held
