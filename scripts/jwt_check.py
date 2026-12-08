"""Whether the Runtime behind a JWT authorizer lets a page in with a Cognito token, as a browser would bring it.

    python scripts/jwt_check.py RUNTIME_ARN TOKEN_FILE [--region ap-northeast-1]

TOKEN_FILE holds an access token (from ``aws cognito-idp initiate-auth``); it is read, never printed.
Three tries: the token (a conversation should start), no token, and a token with its signature spoiled
(both should be refused). A browser cannot set headers on a WebSocket, so the token goes in a subprotocol.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import aiohttp
from yarl import URL


def protocols(token: str) -> list[str]:
    encoded = base64.urlsafe_b64encode(token.encode()).decode().rstrip("=")
    return [f"base64UrlBearerAuthorization.{encoded}", "base64UrlBearerAuthorization"]


async def attempt(name: str, url: str, offered: list[str]) -> None:
    began = time.monotonic()
    async with aiohttp.ClientSession() as http:
        try:
            ws = await http.ws_connect(URL(url, encoded=True), protocols=offered, max_msg_size=0)
        except aiohttp.WSServerHandshakeError as error:
            print(f"{name:>8}: refused ({error.status}) in {time.monotonic() - began:.2f} s")
            return
        # A browser drops a connection whose answer names no protocol it offered.
        chosen = ws.protocol
        print(
            f"{name:>8}: connected in {time.monotonic() - began:.2f} s, subprotocol answered: "
            f"{'none' if not chosen else 'the bare name' if chosen == 'base64UrlBearerAuthorization' else 'the one with the token'}"
        )
        await ws.send_json({"type": "start", "voice": "3", "name": "jwt"})
        async for message in ws:
            if message.type == aiohttp.WSMsgType.TEXT:
                event = json.loads(message.data)
                if event.get("type") in ("session.started", "error"):
                    print(
                        f"{name:>8}: {event['type']} in {time.monotonic() - began:.2f} s"
                        f"{' ' + json.dumps(event.get('error'), ensure_ascii=False) if event['type'] == 'error' else ''}"
                    )
                    break
            elif message.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                print(f"{name:>8}: closed before the conversation began ({ws.close_code})")
                break
        await ws.send_json({"type": "session.close"})
        await asyncio.sleep(1)
        await ws.close()


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("arn")
    parser.add_argument("token_file", type=Path)
    parser.add_argument("--region", default="ap-northeast-1")
    args = parser.parse_args()
    token = args.token_file.read_text().strip()
    session = f"duplex-voice-jwt-{uuid.uuid4()}"
    url = f"wss://bedrock-agentcore.{args.region}.amazonaws.com/runtimes/{quote(args.arn, safe='')}/ws?X-Amzn-Bedrock-AgentCore-Runtime-Session-Id={session}"
    head, payload, signature = token.split(".")
    spoiled = f"{head}.{payload}.{signature[:-4]}{'AAAA' if signature[-4:] != 'AAAA' else 'BBBB'}"
    await attempt("token", url, protocols(token))
    await attempt("none", url, [])
    await attempt("spoiled", url, protocols(spoiled))


if __name__ == "__main__":
    asyncio.run(main())
