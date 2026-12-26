"""What the server is asked for on its command line."""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from urllib.parse import urlsplit

from . import files, llm, pages, voice
from .asr import DEFAULT_MODEL

WEB = Path(__file__).parent / "web"  # the page as built from web/ (npm run build): not kept in git


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    """What was asked for on the command line, refused here if it cannot be had together."""
    parser = argparse.ArgumentParser(prog="duplex_voice", description="The web server: the page, and one conversation per WebSocket.")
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
