"""The web server: the page, and one conversation per WebSocket.

python -m duplex_voice [--port 8787] [--engine PATH/TO/voicevox/run]
"""

from __future__ import annotations

import argparse
import asyncio
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from . import files, live, llm, nova, pages, probe, sandbox, voice, websearch
from .asr import DEFAULT_MODEL, Transcriber
from .conversation import Conversation, Options, make_clips
from .recognizers import TranscribeSession, WhisperSession
from .tts import Polly, Voicevox

WEB = Path(__file__).parent / "web"  # the page as built from web/ (npm run build): not kept in git


async def _watchdog() -> None:
    """Says when something held the event loop, and what: while it is held, no microphone is passed on and no voice goes out.

    The loop beats here; a thread beside it, which a held loop does not stop, looks at what the loop's thread
    is doing when a beat is late, and says where.
    """
    import sys
    import threading
    import traceback

    loop_thread, beat, over = threading.get_ident(), [time.monotonic()], threading.Event()

    def look() -> None:
        told = 0.0
        while not over.wait(0.1):
            late = time.monotonic() - beat[0]
            if late > 0.5 and beat[0] != told:
                told = beat[0]
                frame = sys._current_frames().get(loop_thread)
                where = " <- ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in reversed(traceback.extract_stack(frame)[-6:]))
                print(f"  (the event loop is held, {late:.1f} s so far, at {where})", flush=True)

    threading.Thread(target=look, daemon=True, name="watchdog").start()
    every = 0.1
    try:
        while True:
            before = beat[0] = time.monotonic()
            await asyncio.sleep(every)
            held = time.monotonic() - before - every
            if held > 0.25:
                print(f"  (the event loop was held for {held:.2f} s)", flush=True)
    finally:
        over.set()  # the thread beside it ends with the loop's watch, not with the process


async def _warm(args) -> None:
    """What a conversation does first, done once as the container starts: on one just started each of these held
    the event loop for half a second or more, while someone was in a room. A Runtime starts its containers ahead,
    so this is over before anyone comes in."""
    began = time.monotonic()
    try:
        await nova.client(args.aws_region, args.aws_profile)  # the CRT's first start
        await llm.warm()
    except Exception as error:  # noqa: BLE001 - the conversation will do it, later
        print(f"  (warming up failed: {error})", flush=True)
        return
    print(f"  (warmed up in {time.monotonic() - began:.1f} s)", flush=True)


async def _start(app: web.Application) -> None:
    args = app["args"]
    app["watchdog"] = asyncio.ensure_future(_watchdog())
    if isinstance(app["shelf"], pages.Shelf):
        # The conversations' pages, at an origin of their own: another port of this server's.
        app["shelf_runner"] = web.AppRunner(app["shelf"].app())
        await app["shelf_runner"].setup()
        await web.TCPSite(app["shelf_runner"], args.host, urlsplit(args.pages_origin).port).start()
        print(f"the conversations' pages: kept in {app['shelf'].root}, given out at {args.pages_origin}", flush=True)
    if args.sonic:
        if "tts" in app:

            async def engine() -> None:
                # Beside this in a container it may still be starting, and the Runtime asks /ping meanwhile.
                for _ in range(240):
                    try:
                        print(f"VOICEVOX {await app['tts'].version()} reads what Nova Sonic writes", flush=True)
                        # The first reading of a voice loads it, which takes seconds: now, not in a conversation.
                        await app["tts"].synthesize("あ", 3 if args.speaker is None else args.speaker)
                        app["ready"].set()
                        return
                    except Exception as error:  # noqa: BLE001 - not yet
                        # Why not, each time the reason is another: refused (a signature, a wrong address) reads
                        # unlike not there yet, and neither is to be found out by waiting.
                        why = f"{type(error).__name__}: {error}"
                        if why != app.get("voiceless"):
                            app["voiceless"] = why
                            print(f"  (VOICEVOX not ready at {args.tts_url}: {why})", flush=True)
                        await asyncio.sleep(0.5)
                print(f"VOICEVOX does not answer at {args.tts_url}: {app.get('voiceless')}", flush=True)

            if args.runtime:
                app["engine_wait"] = asyncio.ensure_future(engine())
                app["warm"] = asyncio.ensure_future(_warm(args))
                print(f"Nova Sonic ({nova.MODEL}, {args.aws_region}), {llm.DEEP} behind it, as an AgentCore Runtime on :{args.port}", flush=True)
                return
            try:
                print(f"VOICEVOX {await app['tts'].version()} reads what Nova Sonic writes", flush=True)
                app["ready"].set()
            except Exception:  # noqa: BLE001 - not running
                raise SystemExit(f"VOICEVOX does not answer at {args.tts_url}: start it first") from None
        print(
            f"Nova Sonic ({nova.MODEL}, {args.aws_region}), {llm.DEEP} behind it{' with web search' if args.web_search else ''}"
            f"{', Amazon Transcribe listening alongside' if args.sonic_transcribe else ''}",
            flush=True,
        )
        print(f"listening on http://{args.host}:{args.port}", flush=True)
        return
    if args.live:
        if not await live.api_key():
            print(f"no OpenAI key: set OPENAI_API_KEY, or the keychain item {live.KEYCHAIN}", flush=True)
        print(f"GPT-Live ({args.live_model}), {llm.DEEP} behind it{' with web search' if args.web_search else ''}", flush=True)
        print(f"listening on http://{args.host}:{args.port}", flush=True)
        return
    tts = app["tts"]
    if args.tts == "polly":
        print(await tts.version(), flush=True)
    else:
        try:
            version = await tts.version()
        except Exception:  # noqa: BLE001 - not running
            if not args.engine:
                raise SystemExit(f"VOICEVOX does not answer at {args.tts_url}: start it, or pass --engine PATH") from None
            where = urlsplit(args.tts_url)
            app["voicevox"] = subprocess.Popen(  # noqa: ASYNC220 - started, not waited for
                [args.engine, "--host", str(where.hostname), "--port", str(where.port)],
                cwd=Path(args.engine).parent,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(120):
                    await asyncio.sleep(0.5)
                    try:
                        version = await tts.version()
                        break
                    except Exception:  # noqa: BLE001 - still starting
                        continue
                else:
                    raise SystemExit("VOICEVOX did not start") from None
            except BaseException:
                await _reap(app.pop("voicevox"))  # started here, and nothing after this will stop it
                raise
        print(f"VOICEVOX {version}", flush=True)
    if args.asr == "transcribe":
        app["recognizer"] = lambda: TranscribeSession(args.aws_region, args.aws_profile, vocabulary=args.transcribe_vocabulary)
        print(f"speech recognition: Amazon Transcribe ({args.aws_region})", flush=True)
    else:
        app["asr"] = await asyncio.get_running_loop().run_in_executor(None, Transcriber, args.asr_model)
        app["recognizer"] = lambda: WhisperSession(app["asr"])
        print(f"speech recognition: {args.asr_model}", flush=True)
    print(f"listening on http://{args.host}:{args.port}", flush=True)


async def _reap(engine: subprocess.Popen) -> None:
    """The VOICEVOX started here is ended, and waited for: asked first, then made to."""
    loop = asyncio.get_running_loop()
    if engine.poll() is None:
        engine.terminate()
    try:
        await loop.run_in_executor(None, engine.wait, 5)
    except subprocess.TimeoutExpired:
        engine.kill()
        await loop.run_in_executor(None, engine.wait)


async def _stop(app: web.Application) -> None:
    # What was begun as the server started and may still be going on: none of it is to use, after this, what is closed below.
    begun = [app[name] for name in ("watchdog", "engine_wait", "warm") if name in app] + list(app["clips"].values())
    for task in begun:
        task.cancel()
    await asyncio.gather(*begun, return_exceptions=True)
    if "asr" in app:
        app["asr"].close()
    if "tts" in app:
        await app["tts"].close()
    await llm.close()
    if "shelf_runner" in app:
        await app["shelf_runner"].cleanup()
    if "voicevox" in app:
        await _reap(app["voicevox"])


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
    return web.FileResponse(WEB / "index.html")


async def _speakers(request: web.Request, room: str | None = None) -> web.Response:
    """What a page needs before it starts: the voices, the person, and who is in its room already (``room``, or ``?room=``)."""
    now = nova.room_now(nova.room_key(room if room is not None else request.query.get("room")))
    if request.app["args"].sonic and "tts" in request.app:
        speaker = request.app["args"].speaker
        return web.json_response(
            {
                "speakers": await request.app["tts"].speakers(),
                "default": 3 if speaker is None else speaker,
                "engine": "nova-sonic-voicevox",
                "files": "files" in request.app,
                "persona": request.app["args"].persona or llm.DEFAULT_PERSONA,
                "gate": _gate(request.app["args"]),
                "room": now,
            }
        )
    if request.app["args"].sonic:
        return web.json_response(
            {
                "speakers": [{"id": voice, "name": name} for voice, name in nova.VOICES],
                "default": nova.VOICES[0][0],
                "engine": "nova-sonic",
                "files": "files" in request.app,
                "persona": request.app["args"].persona or voice.PERSONA,
                "gate": _gate(request.app["args"]),
                "room": now,
            }
        )
    if request.app["args"].live:
        return web.json_response(
            {
                "speakers": [{"id": voice, "name": name} for voice, name in live.VOICES],
                "default": live.VOICES[0][0],
                "engine": "gpt-live",
                "files": "files" in request.app,
                "persona": request.app["args"].persona or voice.PERSONA,
                "room": now,
            }
        )
    return web.json_response(
        {
            "speakers": await request.app["tts"].speakers(),
            "default": request.app["options"].speaker,
            "engine": request.app["args"].tts,
            "persona": request.app["options"].persona,
            "room": now,
        }
    )


def _gate(args) -> dict | None:
    """Whether a page may make the conversation a meeting, by what name the model is then called, and how it begins."""
    if not (args.sonic_gate and args.sonic_transcribe):
        return None
    return {"name": args.sonic_gate.split(",")[0], "on": args.sonic_gate_start == "on"}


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
        return await nova.socket(request)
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


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """What was asked for on the command line, refused here if it cannot be had together."""
    parser = argparse.ArgumentParser(prog="duplex_voice", description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--verbose", action="store_true")

    engines = parser.add_argument_group(
        "who listens and speaks", "Without either, the first pipeline: a recognizer, Claude writing the reply, and a voice reading it."
    )
    engines.add_argument(
        "--live", action="store_true", help="GPT-Live does the listening and the speaking (OpenAI, full duplex); opus answers what it hands over"
    )
    engines.add_argument("--live-model", default="gpt-live-1.1")
    engines.add_argument(
        "--sonic", action="store_true", help="Amazon Nova 2.5 Sonic does the listening and the speaking (Bedrock, at --aws-region); opus answers what it asks"
    )
    engines.add_argument(
        "--runtime",
        action="store_true",
        help="with --sonic: serve as Amazon Bedrock AgentCore Runtime asks of a container (0.0.0.0:8080, /ping, /invocations, /ws)",
    )
    engines.add_argument(
        "--probe",
        action="store_true",
        help="with --runtime: /invocations also measures the machine and VOICEVOX on it (op: probe), for whoever may call the Runtime",
    )

    speaking = parser.add_argument_group("the voice")
    speaking.add_argument(
        "--tts", choices=("voicevox", "polly"), default="voicevox", help="voicevox: the engine at --tts-url; polly: Amazon Polly's Japanese voices"
    )
    speaking.add_argument("--tts-url", default="http://127.0.0.1:50021", help="the VOICEVOX engine")
    speaking.add_argument(
        "--tts-segment",
        type=float,
        default=0.7,
        metavar="SECONDS",
        help="VOICEVOX 0.26 on: the voice is played as it is made, this much at a time (0: a phrase whole, as older engines do)",
    )
    speaking.add_argument("--engine", help="the VOICEVOX engine's `run`, started if nothing answers at --tts-url")
    speaking.add_argument("--speaker", type=int, help="the voice a page starts with (default: 3, ずんだもん; polly: 0)")
    speaking.add_argument(
        "--speed",
        type=float,
        help="how fast the voice speaks (default: 1.25; polly: 1.1; with --sonic: 1.0, and more shortens the model's voice as it arrives)",
    )
    speaking.add_argument("--persona", help="who the voice is when the page leaves it empty")
    speaking.add_argument(
        "--pace",
        choices=tuple(voice.PACES),
        default="normal",
        help="with --live or --sonic: how fast the voice is asked to speak (there is no dial; the model is told)",
    )

    hearing = parser.add_argument_group("the ears")
    hearing.add_argument(
        "--asr", choices=("whisper", "transcribe"), default="whisper", help="whisper: on this machine; transcribe: Amazon Transcribe, streamed"
    )
    hearing.add_argument("--asr-model", default=DEFAULT_MODEL, help="the Whisper model")
    hearing.add_argument(
        "--transcribe-vocabulary", metavar="NAME", help="a custom vocabulary of the AWS account's that Transcribe is to use (names it would otherwise mishear)"
    )
    hearing.add_argument("--record-dir", help="keep the user's utterances here (WAV and recognized text)")

    reply = parser.add_argument_group("the reply, in the first pipeline")
    reply.add_argument("--filler-ms", type=int, default=500, help="quiet after a turn before a filler is said; 0: never")
    reply.add_argument(
        "--opener",
        choices=("clip", "any", "model", "off"),
        default="clip",
        help="the first word of a reply: a prepared sound picked from what was said, one that says nothing picked at random (the model then reacts in its own words), one the fast model writes while the user speaks, or none",
    )
    reply.add_argument(
        "--body",
        choices=("haiku", "opus"),
        default="haiku",
        help="who writes the reply: haiku (which hands hard questions to opus), or opus, after a word from haiku that takes what was said",
    )
    reply.add_argument(
        "--stream", action="store_true", help="send a phrase on while it is still being synthesized (polly; at 16 kHz, which is what it streams)"
    )

    sonic = parser.add_argument_group("Nova Sonic")
    sonic.add_argument(
        "--sonic-voice", choices=("nova", "voicevox"), default="nova", help="with --sonic: its own voice, or VOICEVOX at --tts-url reading out what it writes"
    )
    sonic.add_argument(
        "--sonic-transcribe",
        action="store_true",
        help="with --sonic: Amazon Transcribe listens alongside, and what it hears is what opus, the summary and the page are given",
    )
    sonic.add_argument(
        "--sonic-gate",
        metavar="NAME[,NAME...]",
        help="with --sonic-transcribe: Nova Sonic is given the microphone only from an utterance in which Transcribe hears one of these names, until the exchange is over; the rest is only transcribed (a meeting)",
    )
    sonic.add_argument(
        "--sonic-gate-start",
        choices=("on", "off"),
        default="on",
        help="with --sonic-gate: whether a conversation begins as a meeting; the page can switch at any time",
    )

    claude = parser.add_argument_group("Claude")
    claude.add_argument(
        "--claude",
        choices=("anthropic", "bedrock"),
        default="anthropic",
        help="where Claude is asked: Anthropic's API, or Amazon Bedrock in --aws-region (signed as the AWS account)",
    )
    claude.add_argument(
        "--claude-federation",
        action="store_true",
        help="with --claude anthropic: no API key, but Workload Identity Federation: the AWS identity's STS token traded for Anthropic's (the IDs in ANTHROPIC_FEDERATION_RULE_ID, ANTHROPIC_ORGANIZATION_ID, ANTHROPIC_SERVICE_ACCOUNT_ID, ANTHROPIC_WORKSPACE_ID), as on AgentCore Runtime",
    )
    claude.add_argument("--claude-deep", metavar="MODEL", help=f"with --claude bedrock: the model that thinks (default: {llm.BEDROCK_DEEP})")
    claude.add_argument("--claude-fast", metavar="MODEL", help=f"with --claude bedrock: the model that summarizes (default: {llm.BEDROCK_FAST})")
    claude.add_argument("--web-search", action="store_true", help="with --live or --sonic: opus may search the web (Amazon Bedrock AgentCore, at --aws-region)")

    chat = parser.add_argument_group("the chat")
    chat.add_argument(
        "--files",
        metavar="WHERE",
        help="with --live or --sonic: people may attach files to the conversation, and opus may read them and attach its own. "
        "Where they are kept: a directory, or s3://BUCKET[/PREFIX] (read and sent by the pages at S3, at addresses signed here)",
    )
    chat.add_argument(
        "--code-interpreter",
        action="store_true",
        help="with --files: opus may run Python scripts on the files and attach what they make (Amazon Bedrock AgentCore, at --aws-region)",
    )

    chat.add_argument(
        "--pages",
        metavar="WHERE",
        default="pages",
        help="where the pages shown in the conversations' frames (the creature and its place) are kept: each conversation has "
        "its own, a copy of the app's to begin with, which opus may write (with --live or --sonic). A directory (default: "
        "%(default)s), given out by this server at --pages-origin, apart from the app's own page; or s3://BUCKET[/PREFIX], "
        "given out by whatever answers at --pages-origin (deploy/terraform/site.tf)",
    )
    chat.add_argument(
        "--pages-origin",
        metavar="URL",
        help="where a browser finds those pages. For a directory, this server answers there, on --host and the port named "
        "(default: http://HOST:PORT+1); for s3://, the origin of what gives the bucket out (https://HOST)",
    )

    aws = parser.add_argument_group("AWS")
    aws.add_argument("--aws-profile", help="for --asr transcribe and --tts polly (default: the AWS CLI's)")
    aws.add_argument("--aws-region", default="ap-northeast-1")

    args = parser.parse_args(argv)

    if args.live and args.sonic:
        parser.error("--live or --sonic: one of them listens and speaks")
    if args.sonic_gate and not args.sonic_transcribe:
        parser.error("--sonic-gate needs --sonic-transcribe: the names are heard by Transcribe")
    if (args.sonic_transcribe or args.sonic_voice != "nova") and not args.sonic:
        parser.error("--sonic-transcribe and --sonic-voice need --sonic")
    if args.files and not (args.live or args.sonic):
        parser.error("--files needs --live or --sonic: the files are read by opus, behind a voice model")
    if args.files and args.runtime and not args.files.startswith("s3://"):
        parser.error("--files with --runtime needs s3://BUCKET: a page cannot reach a directory through a Runtime")
    if args.files and args.files.startswith("s3://"):
        try:
            files.S3.at(args.files)
        except ValueError as error:
            parser.error(f"--files: {error}")
    if args.code_interpreter and not args.files:
        parser.error("--code-interpreter needs --files: what a script makes is attached")
    if args.probe and not args.runtime:
        parser.error("--probe needs --runtime: it is asked through /invocations")
    if (args.claude_deep or args.claude_fast) and args.claude != "bedrock":
        parser.error("--claude-deep and --claude-fast need --claude bedrock")
    if args.speed is not None and not 0.5 <= args.speed <= 2.0:  # which also refuses what is not a number
        parser.error("--speed is between 0.5 and 2")
    if args.engine:
        if args.live or args.sonic or args.tts != "voicevox":
            parser.error("--engine is for the first pipeline with --tts voicevox: elsewhere the engine is not started from here")
        try:
            where = urlsplit(args.tts_url)
            placed = bool(where.hostname and where.port)
        except ValueError:
            placed = False
        if not placed:
            parser.error("--engine needs a host and a port in --tts-url, to start the engine there")
    if args.runtime:
        if not args.sonic:
            parser.error("--runtime needs --sonic")
        args.host, args.port = "0.0.0.0", 8080
    if args.pages.startswith("s3://"):
        # Given out by something else: nothing is answered here, and the origin is whatever that is at.
        placed = bool(re.fullmatch(r"https://[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+(:[0-9]{1,5})?/?", args.pages_origin or ""))
        try:
            pages.S3Shelf(args.pages, args.pages_origin or "")
        except ValueError as error:
            parser.error(f"--pages: {error}")
        if not placed:
            parser.error("--pages s3://BUCKET needs --pages-origin https://HOST: where the bucket's pages are given out")
        args.pages_origin = args.pages_origin.rstrip("/")
    else:
        if args.runtime:
            parser.error("--runtime needs --pages s3://BUCKET: a browser cannot reach another port of a Runtime")
        args.pages_origin = (args.pages_origin or f"http://{args.host}:{args.port + 1}").rstrip("/")
        try:
            where = urlsplit(args.pages_origin)
            placed = where.scheme in ("http", "https") and bool(where.hostname and where.port) and where.port != args.port
            placed = placed and args.pages_origin == f"{where.scheme}://{where.hostname}:{where.port}"  # and nothing more
        except ValueError:
            placed = False
        if not placed:
            parser.error("--pages-origin is an origin with a port of its own: http://HOST:PORT")
    if args.claude_federation and args.claude != "anthropic":
        parser.error("--claude-federation needs --claude anthropic")
    if not (WEB / "index.html").exists():
        parser.error(f"the page has not been built ({WEB} is empty): npm --prefix web ci && npm --prefix web run build")
    if "Content-Security-Policy" in (WEB / "index.html").read_text():
        # (A policy in the page would hold beside the one sent with it, and keep its frame empty.)
        parser.error(f"the page in {WEB} was built to say its own policy, which is sent with it now: npm --prefix web run build")
    return args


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
    if args.sonic and args.sonic_voice == "voicevox":
        app["tts"] = Voicevox(args.tts_url, speed=args.speed or 1.25, profile=args.aws_profile, segment=args.tts_segment)
    elif args.live or args.sonic:
        pass
    elif args.tts == "polly":
        app["tts"] = Polly(args.aws_region, args.aws_profile, speed=args.speed or 1.1)
        speaker, persona = args.speaker or 0, args.persona or llm.PLAIN_PERSONA
    else:
        app["tts"] = Voicevox(args.tts_url, speed=args.speed or 1.25, profile=args.aws_profile, segment=args.tts_segment)
        speaker, persona = 3 if args.speaker is None else args.speaker, args.persona or llm.DEFAULT_PERSONA
    if not (args.live or args.sonic):
        app["options"] = Options(
            speaker=speaker,
            persona=persona,
            filler_ms=args.filler_ms,
            record_dir=args.record_dir,
            opener=args.opener,
            body=args.body,
            stream=args.stream,
            verbose=args.verbose,
        )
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
    app.on_startup.append(_start)
    app.on_cleanup.append(_stop)
    # Only the engine chosen has its doors: the others' would ask Claude, or open a session, for whoever knocked.
    if args.sonic:
        app.add_routes(nova.routes())
        if args.runtime:
            app.add_routes([web.get("/ping", _ping), web.post("/invocations", _invocations), web.get("/ws", _runtime_socket)])
    elif args.live:
        app.add_routes(nova.routes())
    else:
        # The first pipeline, as a room's engine: a recognizer, Claude and a voice, put together here.
        app["engine"] = lambda on: Conversation(on, app["recognizer"], app["tts"], lambda speaker: _clips(app, speaker), app["options"])
        app.add_routes(nova.routes())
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
    app.router.add_static("/", WEB)
    return app


def main() -> None:
    args = arguments()
    web.run_app(application(args), host=args.host, port=args.port, print=None)
