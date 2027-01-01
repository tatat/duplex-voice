"""The door: a page's WebSocket comes in, and is put into its room."""

from __future__ import annotations

import asyncio
import base64
import json
import uuid

from aiohttp import web

from .rooms import ROOMS, Participant, Room, room_key
from .session import Session

CALL = "通話の相手"  # what the sound of a call is known by in the room: whoever is on the other end, all as one


def signed_in(request: web.Request) -> str:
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


async def socket(request: web.Request) -> web.WebSocketResponse:
    """A page joins a room (``room`` in its first message or the address; a new one if it names none), and talks there until it goes."""
    ws = web.WebSocketResponse(max_msg_size=4 * 1024 * 1024)
    await ws.prepare(request)
    asked = await ws.receive_json()
    key = room_key(asked.get("room") or request.query.get("room")) or uuid.uuid4().hex[:12]
    room = ROOMS.get(key)
    there = room is not None and room.task is not None and not room.task.done()
    offers = isinstance(asked.get("sdp"), str)  # a page whose voice goes between it and the engine (WebRTC)
    if room and there and room.direct != offers:
        # One conversation has one way for its voice: a page that brings another is not let in.
        await ws.send_json({"type": "error", "error": {"message": "この部屋の会話には、この接続方法では入れません。"}})
        await ws.close()
        return ws
    call = asked.get("call") is True  # the sound of a call, brought in by a page that is in the room already
    if call and (offers or not (room and there and room.pages())):
        await ws.send_json({"type": "error", "error": {"message": "通話の音は、会話が始まっている部屋にだけ入力できます。"}})
        await ws.close()
        return ws
    if room is None or not there or offers:
        # (A page with an offer begins its own: the one this room had, whose page is the only one in it, is left to end.)
        room = ROOMS[key] = Room(key)
        room.direct = offers
        session = Session(room, asked, request.app["args"], request.app["engine"], request.app["shelf"], request.app.get("files"))
        room.task = asyncio.ensure_future(session.run())
    room.count += 1
    # Who signed in, where the page came with a token; else what the page calls itself.
    signed = signed_in(request)

    def cut() -> None:
        if request.transport is not None:
            request.transport.abort()  # not closed: a close would wait behind what is not getting through

    me = Participant(ws, CALL if call else (signed or str(asked.get("name") or "").strip())[:20] or f"参加者{room.count}", cut)
    me.call = call
    # The others' voices: asked for (true), or asked for as Opus where their pages make it ("opus"); and whether this
    # page's own microphone comes as Opus packets, and not as samples.
    me.voices, me.opus = asked.get("voices") in (True, "opus"), asked.get("voices") == "opus"
    me.packs = asked.get("opus") is True
    if request.app["args"].runtime:
        print(f"room {key}: {f'signed in as {me.name}' if signed else 'no token'}", flush=True)
    room.inbox.put_nowait((me, "join"))
    try:
        async for message in ws:
            room.inbox.put_nowait((me, message))
    finally:
        room.inbox.put_nowait((me, None))
        await me.written(0)  # nothing more can be written to it
    return ws
