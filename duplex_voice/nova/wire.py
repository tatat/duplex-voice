"""Bedrock's bidirectional stream, as Nova Sonic is spoken to over it: the events that go in, and a stream held open."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from typing import Any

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

from .. import aws

MODEL = "amazon.nova-2-5-sonic"
# The first two are the voices said to speak several languages.
VOICES = [("tiffany", "tiffany（女性・多言語）"), ("matthew", "matthew（男性・多言語）")] + [
    (name, f"{name}（{locale}）")
    for name, locale in (
        ("amy", "英"),
        ("olivia", "豪"),
        ("kiara", "印・女性"),
        ("arjun", "印・男性"),
        ("ambre", "仏・女性"),
        ("florian", "仏・男性"),
        ("beatrice", "伊・女性"),
        ("lorenzo", "伊・男性"),
        ("tina", "独・女性"),
        ("lennart", "独・男性"),
        ("lupe", "西・女性"),
        ("carlos", "西・男性"),
        ("carolina", "葡・女性"),
        ("leo", "葡・男性"),
    )
]

PROMPT, MICROPHONE = "prompt", "microphone"  # a stream has one prompt, and in it one microphone
PLAIN = {"mediaType": "text/plain"}
AUDIO = {"mediaType": "audio/lpcm", "sampleRateHertz": 24000, "sampleSizeBits": 16, "channelCount": 1, "audioType": "SPEECH", "encoding": "base64"}


async def client(region: str, profile: str | None):
    """A Bedrock client signed in as botocore finds the profile. One per conversation: a connection kept
    from an earlier one may have died meanwhile (the machine slept), and then says nothing."""
    config = await AsyncBedrockRuntimeConfig.resolve(
        region=region,
        transport=AWSCRTHTTPClient(),
        aws_credentials_identity_resolver=aws.Resolver(profile),
    )
    return AsyncBedrockRuntimeClient(config=config)


def text(name: str, role: str, content: str, interactive: bool = False) -> list[dict]:
    """Something in writing: the instructions, a turn of the past, or (``interactive``) words put to the model as if said now."""
    return [
        {
            "contentStart": {
                "promptName": PROMPT,
                "contentName": name,
                "type": "TEXT",
                "interactive": interactive,
                "role": role,
                "textInputConfiguration": PLAIN,
            }
        },
        {"textInput": {"promptName": PROMPT, "contentName": name, "content": content}},
        {"contentEnd": {"promptName": PROMPT, "contentName": name}},
    ]


def tool_result(use: str, result: dict, name: str) -> list[dict]:
    """What a tool the model called (``use``: the call's id) came back with."""
    return [
        {
            "contentStart": {
                "promptName": PROMPT,
                "contentName": name,
                "type": "TOOL",
                "role": "TOOL",
                "interactive": False,
                "toolResultInputConfiguration": {"toolUseId": use, "type": "TEXT", "textInputConfiguration": PLAIN},
            }
        },
        {"toolResult": {"promptName": PROMPT, "contentName": name, "content": json.dumps(result, ensure_ascii=False)}},
        {"contentEnd": {"promptName": PROMPT, "contentName": name}},
    ]


def tool(name: str, description: str, schema: dict) -> dict:
    return {"toolSpec": {"name": name, "description": description, "inputSchema": {"json": json.dumps(schema)}}}


def microphone() -> dict:
    """The microphone opens: from here on the model listens."""
    return {
        "contentStart": {
            "promptName": PROMPT,
            "contentName": MICROPHONE,
            "type": "AUDIO",
            "interactive": True,
            "role": "USER",
            "audioInputConfiguration": AUDIO,
        }
    }


def audio(frame: bytes) -> dict:
    """A frame of the microphone."""
    return {"audioInput": {"promptName": PROMPT, "contentName": MICROPHONE, "content": base64.b64encode(frame).decode()}}


SILENCE = audio(bytes(960))  # 20 ms of it


class Link:
    """A stream to the model, open.

    ``told``: the conversation it was told when it began; ``fresh``: it has been told one and the user has not spoken
    since, so it has nothing to say yet; ``role`` and ``stage``: whose words it is sending now, and whether they are
    about to be said or have been; ``whose``: whose microphone it is being played, or was last; ``speaker``: whose
    utterance it is hearing, or heard last (what it then says of that utterance comes later, when the microphone may
    be someone else's); ``ended``: when it took that utterance to be over; ``knew``: when it was told, as it began,
    what the creature had been doing and how things were with it.
    """

    def __init__(self, stream, told: list[dict] | None = None) -> None:
        self.stream = stream
        self.told = told or []
        self.fresh = bool(told)
        self.role, self.stage = "", ""
        self.whose: Any = None
        self.speaker: Any = None
        self.ended = 0.0
        self.knew = 0.0
        self.gone = False  # its end has been told to the conversation, which is said once
        self._lock = asyncio.Lock()  # events of one content block must not be interleaved with another's

    async def send(self, *events: dict) -> None:
        async with self._lock:
            for event in events:
                await self.stream.input_stream.send(
                    InvokeModelWithBidirectionalStreamInputChunk(
                        value=BidirectionalInputPayloadPart(bytes_=json.dumps({"event": event}, ensure_ascii=False).encode())
                    )
                )

    async def events(self):
        """What the model sends, one event at a time ((its kind, its body)), until the stream ends."""
        _, output = await self.stream.await_output()
        while True:
            result = await output.receive()
            if result is None:
                return
            data = getattr(getattr(result, "value", None), "bytes_", None)
            if data:
                event = json.loads(data.decode())["event"]
                kind = next(iter(event))
                yield kind, event[kind]

    async def close(self) -> None:
        """Say goodbye if it can still be said, and close our side whether it could or not."""
        with contextlib.suppress(Exception):  # already gone, or not answering
            await asyncio.wait_for(
                self.send(
                    {"contentEnd": {"promptName": PROMPT, "contentName": MICROPHONE}},
                    {"promptEnd": {"promptName": PROMPT}},
                    {"sessionEnd": {}},
                ),
                3,
            )
        with contextlib.suppress(Exception):
            await self.stream.input_stream.close()


OPENING = 15.0  # seconds a stream is given to open: one takes a second or so


async def open(region: str, profile: str | None, told: list[dict] | None = None) -> Link:
    """A new stream to the model, with nothing said on it yet."""
    bedrock = await client(region, profile)
    try:
        # With credentials that have expired the SDK neither opens a stream nor raises: it is not waited for forever.
        async with asyncio.timeout(OPENING):
            stream = await bedrock.invoke_model_with_bidirectional_stream(InvokeModelWithBidirectionalStreamOperationInput(model_id=MODEL))
    except TimeoutError:
        raise RuntimeError(f"no stream was opened in {OPENING:.0f} s (the AWS credentials may have expired)") from None
    return Link(stream, told)
