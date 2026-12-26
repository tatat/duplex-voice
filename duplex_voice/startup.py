"""What the server starts as it begins, before anyone comes in, and ends as it stops."""

from __future__ import annotations

import asyncio
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from . import live, llm, nova, pages
from .asr import Transcriber
from .recognizers import TranscribeSession, WhisperSession


async def start(app: web.Application) -> None:
    """The server begins: what its engine needs is started, or found to be there."""
    args = app["args"]
    app["watchdog"] = asyncio.ensure_future(_watchdog())
    if isinstance(app["shelf"], pages.Shelf):
        # The conversations' pages, at an origin of their own: another port of this server's.
        app["shelf_runner"] = web.AppRunner(app["shelf"].app())
        await app["shelf_runner"].setup()
        await web.TCPSite(app["shelf_runner"], args.host, urlsplit(args.pages_origin).port).start()
        print(f"the conversations' pages: kept in {app['shelf'].root}, given out at {args.pages_origin}", flush=True)
    if args.sonic:
        await _start_sonic(app, args)
    elif args.live:
        await _start_live(args)
    else:
        await _start_pipeline(app, args)


async def _start_sonic(app: web.Application, args) -> None:
    if "tts" in app:

        async def engine() -> None:
            # Beside this in a container it may still be starting, and the Runtime asks /ping meanwhile.
            for _ in range(240):
                try:
                    print(f"VOICEVOX {await app['tts'].version()} reads what Nova Sonic writes", flush=True)
                    # The first reading of a voice loads it, which takes seconds: now, not in a conversation.
                    await app["tts"].synthesize("あ", app["engine"].voice)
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


async def _start_live(args) -> None:
    if not await live.api_key():
        print(f"no OpenAI key: set OPENAI_API_KEY, or the keychain item {live.KEYCHAIN}", flush=True)
    print(f"GPT-Live ({args.live_model}), {llm.DEEP} behind it{' with web search' if args.web_search else ''}", flush=True)
    print(f"listening on http://{args.host}:{args.port}", flush=True)


async def _start_pipeline(app: web.Application, args) -> None:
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


async def stop(app: web.Application) -> None:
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
