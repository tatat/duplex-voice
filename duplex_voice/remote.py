"""The page here, the conversation on AWS: this server only passes things along.

With ``--remote ARN`` the app itself runs as an Amazon Bedrock AgentCore Runtime
(``python -m duplex_voice --runtime`` in a container: see ``deploy/``). A browser
cannot sign a request as an AWS identity, so this server does: it serves the page,
and relays the page's WebSocket and its one question (which voices?) to the Runtime.

A room (``?room=`` on the page's socket) is one Runtime session, that is, one container:
everyone in it talks to the same conversation, and rooms do not share one. The question of
voices goes to a session of its own, which is started by the first page and stays warm.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from urllib.parse import quote

import aiohttp
from aiohttp import web
from yarl import URL

from . import aws

SESSION_HEADER = "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id"
_session = f"duplex-voice-{uuid.uuid4()}"  # 33 characters at least


def _room(request: web.Request) -> str:
    """The room the page names, as the page itself would have written it."""
    return re.sub(r"[^A-Za-z0-9_-]", "", request.query.get("room", ""))[:64]


def _room_session(room: str) -> str:
    """The Runtime session of a room: the same for everyone in it, and 33 characters at least."""
    session = f"duplex-voice-room-{room}" if room else _session
    return session + "-" * max(0, 33 - len(session))


def _signed(arn: str, region: str, profile: str | None, session: str) -> tuple[str, dict]:
    """The Runtime's WebSocket address, and the headers that prove who asks."""
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.credentials import Credentials

    found = aws.exported(profile)
    host = f"bedrock-agentcore.{region}.amazonaws.com"
    path = f"/runtimes/{quote(arn, safe='')}/ws"
    request = AWSRequest(method="GET", url=f"https://{host}{path}", headers={"host": host, SESSION_HEADER: session})
    SigV4Auth(Credentials(found["AccessKeyId"], found["SecretAccessKey"], found.get("SessionToken")), "bedrock-agentcore", region).add_auth(request)
    return f"wss://{host}{path}", dict(request.headers)


def _ask(arn: str, region: str, profile: str | None, session: str, payload: dict) -> dict:
    import boto3

    found = aws.exported(profile)
    client = boto3.client(
        "bedrock-agentcore", region_name=region, aws_access_key_id=found["AccessKeyId"],
        aws_secret_access_key=found["SecretAccessKey"], aws_session_token=found.get("SessionToken"),
    )
    answer = client.invoke_agent_runtime(
        agentRuntimeArn=arn, runtimeSessionId=session, payload=json.dumps(payload).encode(), contentType="application/json",
    )
    return json.loads(answer["response"].read())


async def _speakers(request: web.Request) -> web.Response:
    args = request.app["args"]
    began = time.monotonic()
    # Asked in the room's own session: the container that will hold the conversation starts now, while the
    # page is being looked at, and not when the first person begins to talk. No container is woken for nothing.
    session = _room_session(_room(request))
    try:
        found = await asyncio.get_running_loop().run_in_executor(
            None, _ask, args.remote, args.aws_region, args.aws_profile, session, {"op": "speakers"},
        )
    except Exception as error:  # noqa: BLE001 - the page says what went wrong
        print(f"remote: the Runtime did not answer: {error}", flush=True)
        return web.json_response({"error": str(error)}, status=502)
    print(f"remote: the Runtime answered in {time.monotonic() - began:.1f} s", flush=True)
    return web.json_response(found)


async def _relay(request: web.Request) -> web.WebSocketResponse:
    args = request.app["args"]
    ws = web.WebSocketResponse(max_msg_size=4 * 1024 * 1024)
    await ws.prepare(request)
    began = time.monotonic()
    room = _room(request)
    session = _room_session(room)
    url, headers = await asyncio.get_running_loop().run_in_executor(None, _signed, args.remote, args.aws_region, args.aws_profile, session)
    async with aiohttp.ClientSession() as http:
        try:
            # The address exactly as it was signed: left to itself, the library would write the ARN's colons back.
            upstream = await http.ws_connect(URL(url, encoded=True), headers=headers, max_msg_size=0, heartbeat=20)
        except aiohttp.WSServerHandshakeError as error:
            print(f"remote: the Runtime refused the connection: {error.status} {error.message}", flush=True)
            await ws.send_json({"type": "error", "error": {"message": f"Runtime につなげません（{error.status}）"}})
            return ws
        print(f"remote: connected to the Runtime in {time.monotonic() - began:.2f} s{f'  room {room}' if room else ''}", flush=True)

        async def pass_on(source, sink) -> None:
            async for message in source:
                if message.type == aiohttp.WSMsgType.BINARY:
                    await sink.send_bytes(message.data)
                elif message.type == aiohttp.WSMsgType.TEXT:
                    await sink.send_str(message.data)

        tasks = [asyncio.ensure_future(pass_on(ws, upstream)), asyncio.ensure_future(pass_on(upstream, ws))]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await upstream.close()
    if not ws.closed:
        await ws.close()
    return ws


def routes() -> list[web.RouteDef]:
    return [web.get("/api/speakers", _speakers), web.get("/ws/sonic", _relay)]
