"""The web server: the page, and one conversation per WebSocket.

python -m duplex_voice [--port 8787] [--engine PATH/TO/voicevox/run]
"""

from __future__ import annotations

import argparse
import asyncio
import time
from urllib.parse import urlsplit

from aiohttp import web

from . import arguments, engines, files, llm, pages, probe, sandbox, startup, websearch
from .conversation import make_clips
from .room import room_key, room_now, socket
from .tts import Polly, Voicevox


async def _clips(app: web.Application, speaker: int):
    if "voices" not in app:
        app["voices"] = {voice["id"] for voice in await app["tts"].speakers()}
    if speaker not in app["voices"]:  # a page names the voice: nothing is made, or kept, for one there is not
        raise ValueError(f"no such voice: {speaker}")
    made = app["clips"].get(speaker)
    if made is None:  # made once, for every conversation that asks while they are being made too
        made = app["clips"][speaker] = asyncio.ensure_future(make_clips(app["tts"], speaker))
    try:
        return await asyncio.shield(made)  # one conversation going away does not take them from the others
    except Exception:
        if app["clips"].get(speaker) is made:
            del app["clips"][speaker]  # not made: the next to ask tries again
        raise


def policy(frames: list[str], reach: list[str], pictures: list[str]) -> str:
    """What the app's page may load and reach (its Content-Security-Policy, which whoever gives the page out sends
    with it: here, and deploy/terraform/site.tf): its own files, and nothing sent anywhere but where it came from
    and ``reach``; pictures from ``pictures`` too; in its frame, what is at ``frames`` and nothing else (not what is
    at the page's own origin, which the page itself is); and the page itself in nobody's frame. (What a script that
    got into the page could still do is take the whole page somewhere else, with what it read in the address: no
    policy holds a page where it is.)"""
    said = {"img-src 'self'": pictures, "connect-src 'self'": reach, "frame-src": frames or ["'none'"]}
    return "; ".join([*POLICY[:3], *(" ".join([directive, *more]) for directive, more in said.items()), *POLICY[3:]])


POLICY = [
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "worker-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
]


async def _index(request: web.Request) -> web.StreamResponse:
    return web.FileResponse(arguments.WEB / "index.html")


async def _speakers(request: web.Request, room: str | None = None) -> web.Response:
    """What a page needs before it starts: the voices, the person, and who is in its room already (``room``, or ``?room=``)."""
    return web.json_response(
        {
            **await request.app["engine"].offer(),
            "files": "files" in request.app,
            "room": room_now(room_key(room if room is not None else request.query.get("room"))),
        }
    )


async def _ping(request: web.Request) -> web.Response:
    """AgentCore Runtime asks this to know the container lives; busy while someone is talking, so it is not put to sleep."""
    return web.json_response({"status": "HealthyBusy" if request.app["talking"] else "Healthy", "time_of_last_update": int(time.time())})


async def _voiced(app: web.Application) -> None:
    """VOICEVOX answers, where it reads what is said: waited for as a container starts, and said, with the reason, if it does not come."""
    if "tts" not in app:
        return
    try:
        await asyncio.wait_for(app["ready"].wait(), 120)
    except TimeoutError:
        raise web.HTTPServiceUnavailable(text=f"VOICEVOX is not answering: {app.get('voiceless', 'no reason known yet')}") from None


async def _invocations(request: web.Request) -> web.Response:
    """AgentCore Runtime's one HTTP door: what a page would otherwise ask with a GET."""
    try:
        asked = await request.json() if request.can_read_body else {}
    except ValueError:
        asked = None
    if not isinstance(asked, dict):
        return web.json_response({"error": "a JSON object is asked for"}, status=400)
    if asked.get("op") == "speakers":
        await _voiced(request.app)
        return await _speakers(request, asked.get("room"))
    if asked.get("op") == "probe":
        # It starts another VOICEVOX beside the one in use, for whoever may come in by this door: only where that was asked for.
        if not request.app["args"].probe:
            return web.json_response({"error": "the probe is not open here: start the server with --probe"}, status=403)
        try:
            return web.json_response(await probe.run(asked, request.app.get("tts")))
        except ValueError as error:
            return web.json_response({"error": str(error)}, status=400)
    return web.json_response({"error": f"unknown op: {asked.get('op')!r}"}, status=400)


async def _runtime_socket(request: web.Request) -> web.WebSocketResponse:
    request.app["talking"] += 1
    try:
        await _voiced(request.app)
        return await socket(request)
    finally:
        request.app["talking"] -= 1


@web.middleware
async def _same_origin(request: web.Request, handler):
    """Only this server's own page may open its sockets and post to it.

    A browser lets any page it has open try a WebSocket to this machine, and send a POST to it, and says which
    page it is for (``Origin``): another site's page in the same browser would otherwise get a conversation, or
    have Claude asked, at this server's cost. What is not a browser sends no Origin, and is let through as before."""
    origin = request.headers.get("Origin")
    acts = request.method not in ("GET", "HEAD", "OPTIONS") or request.headers.get("Upgrade", "").lower() == "websocket"
    if origin is not None and acts and urlsplit(origin).netloc != request.host:
        print(f"  (refused: {request.method} {request.path} for a page at {origin[:80]})", flush=True)
        raise web.HTTPForbidden(text="this server answers its own page only")
    return await handler(request)


def application(args: argparse.Namespace) -> web.Application:
    """The server as ``args`` ask for it: where Claude is asked, the voice, and the routes of the engine chosen."""
    if args.claude_federation:
        llm.federate(args.aws_region, args.aws_profile)
    if args.claude == "bedrock":
        llm.bedrock(args.aws_region, args.aws_profile, args.claude_deep, args.claude_fast)
    if args.web_search:
        websearch.enable(args.aws_region, args.aws_profile)
    if args.code_interpreter:
        sandbox.enable(args.aws_region, args.aws_profile)
    # A Runtime is reached through AgentCore's door, which lets in who it should; its page lives elsewhere.
    app = web.Application(middlewares=[] if args.runtime else [_same_origin])
    app["args"] = args
    if not (args.live or args.sonic) and args.tts == "polly":
        app["tts"] = Polly(args.aws_region, args.aws_profile, speed=args.speed or 1.1)
    elif not args.live and (not args.sonic or args.sonic_voice == "voicevox"):
        app["tts"] = Voicevox(args.tts_url, speed=args.speed or 1.25, profile=args.aws_profile, segment=args.tts_segment)
    if args.sonic:
        app["engine"] = engines.nova_sonic(args, app.get("tts"))
    elif args.live:
        app["engine"] = engines.gpt_live(args)
    else:
        # (What recognizes is there once the server has started.)
        app["engine"] = engines.pipeline(args, app["tts"], lambda: app["recognizer"](), lambda speaker: _clips(app, speaker))
    app["clips"] = {}
    app["talking"] = 0
    app["ready"] = asyncio.Event()  # with --runtime: VOICEVOX answers

    async def fresh(request: web.Request, response: web.StreamResponse) -> None:
        # The page and its scripts change between runs: a browser must ask each time whether its copy still holds.
        response.headers.setdefault("Cache-Control", "no-cache")
        # All that is answered here says what the page may load and reach, by whatever address the page is asked for.
        # Its frame holds the conversations' pages, at the origin they are given out at; with files in a bucket, the
        # page posts to the bucket and reads from it by itself.
        kept = app.get("files")
        bucket = [kept.origin] if isinstance(kept, files.S3) else []
        response.headers["Content-Security-Policy"] = policy([app["shelf"].origin], bucket, bucket)

    app.on_response_prepare.append(fresh)
    app.on_startup.append(startup.start)
    app.on_cleanup.append(startup.stop)
    # The pages' socket is at /ws whichever engine talks: the address AgentCore Runtime asks for.
    app.add_routes([web.get("/ws", _runtime_socket if args.runtime else socket)])
    if args.runtime:
        app.add_routes([web.get("/ping", _ping), web.post("/invocations", _invocations)])
    if args.files:
        if args.files.startswith("s3://"):
            app["files"] = files.S3.at(args.files, args.aws_region, args.aws_profile)
        else:
            app["files"] = files.Local(args.files)
            app.add_routes(app["files"].routes())
    if args.pages.startswith("s3://"):
        app["shelf"] = pages.S3Shelf(args.pages, args.pages_origin, args.aws_region, args.aws_profile)
        print(f"the conversations' pages: kept in {app['shelf'].root}, given out at {args.pages_origin}", flush=True)
    else:
        app["shelf"] = pages.Shelf(args.pages, args.pages_origin)
    app.add_routes([web.get("/", _index), web.get("/index.html", _index), web.get("/api/speakers", _speakers)])
    app.router.add_static("/", arguments.WEB)
    return app


def main() -> None:
    args = arguments.parse()
    web.run_app(application(args), host=args.host, port=args.port, print=None)
