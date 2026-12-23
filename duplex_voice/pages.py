"""What a conversation's pages show in their frame, and what can be done to it.

A page is a directory of files a browser is given as they are (HTML, scripts), drawn in a frame of the app's page,
with a definition beside them (``definition.json``). The definition is all the server reads: the operations there
are, each with its arguments; what may be chosen while nothing goes on; what is done when the expert is asked. From
it come the tool the models are given, the words of the record they read back, and what the creature does by itself
(character.py). What an operation looks like is the page's own: it is sent every operation with when it happened,
and draws what it likes from them.

The app comes with one (``START``), which every conversation begins with a copy of, as its draft (Draft). It is
written from there in the conversation (writer.py, with the tools at the end): a file at a time into the draft, which
is shown when asked, as a copy that stays as it was. The conversations' pages are kept in a directory and given out
at an origin of their own (Shelf), or kept in a bucket which something else gives out (S3Shelf); either way not at
the app's page's origin: what is written in a conversation is run in a browser, and is kept from all that the app's
own origin may reach.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import math
import re
import secrets
import shutil
from pathlib import Path
from typing import Any

from aiohttp import web
from botocore.exceptions import BotoCoreError, ClientError
from strands import tool
from strands.types.tools import ToolContext

HERE = Path(__file__).parent / "pages"  # the page the app comes with, which every conversation begins with a copy of
NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
OPS, CHOICES, IDLE = 8, 40, 40  # operations of a definition, values of an argument, things to do while idle, at most


def _finite(value: int | float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:  # an integer too large to be a float
        return False


class Unfit(ValueError):
    """A definition that cannot be used, or an operation that is not one of a definition's: said in words."""


@dataclasses.dataclass(frozen=True)
class Arg:
    """An argument of an operation: one of ``choices`` (each with what it is called in the record), a number within
    ``least``..``most``, or yes or no."""

    type: str  # "string" (one of choices), "number", "boolean"
    description: str = ""
    choices: tuple[str, ...] = ()
    words: dict[str, str] = dataclasses.field(default_factory=dict)
    least: float | None = None
    most: float | None = None

    def schema(self) -> dict[str, Any]:
        """As a tool's input says it."""
        out: dict[str, Any] = {"type": self.type}
        if self.choices:
            out["enum"] = list(self.choices)
        if self.least is not None:
            out["minimum"] = self.least
        if self.most is not None:
            out["maximum"] = self.most
        return out

    def wrong(self, value: object) -> bool:
        if self.type == "string":
            return value not in self.choices
        if self.type == "boolean":
            return not isinstance(value, bool)
        if isinstance(value, bool) or not isinstance(value, int | float) or not _finite(value):
            return True
        return (self.least is not None and value < self.least) or (self.most is not None and value > self.most)


@dataclasses.dataclass(frozen=True)
class Op:
    """Something that can be done. ``told``: the line of the record for it, with ``{arg}`` where an argument goes;
    without one it is drawn and not recorded (a face that lasts a moment)."""

    say: str
    args: dict[str, Arg]
    told: str = ""

    def schema(self) -> dict[str, Any]:
        """As the one tool's input has it: the argument itself where there is one, an object of them where there
        are more, yes where there is none."""
        about = "\n".join([self.say, *(arg.description for arg in self.args.values() if arg.description)])
        if not self.args:
            return {"type": "boolean", "enum": [True], "description": about}
        if len(self.args) == 1:
            return {**next(iter(self.args.values())).schema(), "description": about}
        return {
            "type": "object",
            "description": about,
            "properties": {key: arg.schema() for key, arg in self.args.items()},
            "required": list(self.args),
            "additionalProperties": False,
        }

    def given(self, value: object) -> dict | None:
        """The arguments, from what a tool was given for this operation (``schema``); None: not what it takes."""
        if not self.args:
            return {} if value is True else None
        args = {next(iter(self.args)): value} if len(self.args) == 1 else value
        return args if isinstance(args, dict) and self.fits(args) else None

    def fits(self, args: object) -> bool:
        """Whether these are its arguments, all of them and as it takes them."""
        return isinstance(args, dict) and set(args) == set(self.args) and not any(arg.wrong(args[key]) for key, arg in self.args.items())

    def line(self, args: dict) -> str:
        """The record's line for it."""
        return re.sub(r"\{(\w+)\}", lambda found: self.args[found[1]].words.get(args[found[1]], str(args[found[1]])), self.told)


@dataclasses.dataclass(frozen=True)
class Done:
    """An operation with its arguments, as a definition names one: to begin with, while idle, when the expert is asked."""

    op: str
    args: dict
    stay: tuple[float, float] = (10.0, 16.0)  # seconds it is kept up, when chosen while idle: between these


@dataclasses.dataclass(frozen=True)
class Definition:
    name: str
    describe: str  # for the voice model's instructions: what it is, where it lives, what it can really do there
    direct: str  # for whoever reads the voice's words for something to do: which words mean which operation
    ops: dict[str, Op]
    idle: tuple[Done, ...]
    asking: Done | None  # done when the expert is asked something
    begin: Done | None  # how things are to begin with, where the record should say so

    def schema(self) -> dict[str, Any]:
        """The input of the one tool by which any of the operations is done."""
        return {"type": "object", "properties": {name: op.schema() for name, op in self.ops.items()}}

    def given(self, value: object) -> dict[str, dict]:
        """The operations a tool was given (``schema``), each with its arguments: those that are the definition's,
        as it takes them, and nothing of the rest."""
        if isinstance(value, str):
            try:
                value = json.loads(value or "{}")
            except ValueError:
                return {}
        if not isinstance(value, dict):
            return {}
        found = {name: self.ops[name].given(value[name]) for name in self.ops if name in value}
        return {name: args for name, args in found.items() if args is not None}


def _text(value: object, what: str, most: int = 2000, needed: bool = True) -> str:
    if value is None and not needed:
        return ""
    if not isinstance(value, str) or (needed and not value.strip()) or len(value) > most:
        raise Unfit(f"{what}: a text of at most {most} characters is asked for")
    return value


def _arg(given: object, what: str) -> Arg:
    if not isinstance(given, dict):
        raise Unfit(f"{what}: an object is asked for")
    description = _text(given.get("description"), f"{what}.description", needed=False)
    kind = given.get("type", "string" if "enum" in given else None)
    if kind == "string":
        choices = given.get("enum")
        if not isinstance(choices, list) or not 1 <= len(choices) <= CHOICES or not all(isinstance(c, str) and NAME.fullmatch(c) for c in choices):
            raise Unfit(f"{what}.enum: 1 to {CHOICES} names are asked for (a-z, 0-9, _), and a string argument is one of them")
        if len(set(choices)) != len(choices):
            raise Unfit(f"{what}.enum: a name twice")
        words = given.get("words", {})
        if not isinstance(words, dict) or not set(words) <= set(choices) or not all(isinstance(w, str) and 0 < len(w) <= 200 for w in words.values()):
            raise Unfit(f"{what}.words: a phrase for each of the enum's names is asked for")
        return Arg("string", description, tuple(choices), dict(words))
    if kind == "number":
        least, most = given.get("minimum"), given.get("maximum")
        if isinstance(least, bool) or isinstance(most, bool) or not isinstance(least, int | float) or not isinstance(most, int | float):
            raise Unfit(f"{what}: a number has a minimum and a maximum")
        if not _finite(least) or not _finite(most) or least > most:
            raise Unfit(f"{what}: a number has a minimum and a maximum")
        return Arg("number", description, least=least, most=most)
    if kind == "boolean":
        return Arg("boolean", description)
    raise Unfit(f"{what}.type: string (with enum), number or boolean")


def _done(given: object, ops: dict[str, Op], what: str) -> Done:
    if not isinstance(given, dict) or not isinstance(given.get("op"), str) or given["op"] not in ops:
        raise Unfit(f"{what}.op: one of the definition's operations is asked for")
    op, args = ops[given["op"]], given.get("args", {})
    if not op.fits(args):
        raise Unfit(f"{what}.args: not what {given['op']} takes")
    stay = given.get("stay", [10, 16])
    if not (
        isinstance(stay, list)
        and len(stay) == 2
        and all(not isinstance(s, bool) and isinstance(s, int | float) for s in stay)
        and 1 <= stay[0] <= stay[1] <= 3600
    ):
        raise Unfit(f"{what}.stay: two numbers of seconds, the least and the most (1 to 3600)")
    return Done(given["op"], dict(args), (float(stay[0]), float(stay[1])))


def definition(given: object) -> Definition:
    """A definition, from what its file holds; Unfit, with what is wrong, where it cannot be used."""
    if not isinstance(given, dict):
        raise Unfit("the definition is an object")
    listed = given.get("ops")
    if not isinstance(listed, dict) or not 1 <= len(listed) <= OPS:
        raise Unfit(f"ops: 1 to {OPS} operations are asked for")
    ops: dict[str, Op] = {}
    for name, op in listed.items():
        if not isinstance(name, str) or not NAME.fullmatch(name) or name == "type":  # (which an event names its kind by)
            raise Unfit(f'ops.{name}: a name is a-z, 0-9 and _, beginning with a letter, and not "type"')
        if not isinstance(op, dict) or not isinstance(op.get("args", {}), dict) or len(op.get("args", {})) > 4:
            raise Unfit(f"ops.{name}: an object with say, args (4 at most) and told is asked for")
        args = {key: _arg(arg, f"ops.{name}.args.{key}") for key, arg in op.get("args", {}).items()}
        if not all(NAME.fullmatch(key) for key in args):
            raise Unfit(f"ops.{name}.args: a name is a-z, 0-9 and _, beginning with a letter")
        told = _text(op.get("told"), f"ops.{name}.told", 300, needed=False)
        unknown = set(re.findall(r"\{(\w+)\}", told)) - set(args)
        if unknown or re.search(r"[{}]", re.sub(r"\{\w+\}", "", told)):
            raise Unfit(f"ops.{name}.told: a brace is only for {{arg}}, with one of its arguments ({', '.join(args) or 'it has none'})")
        ops[name] = Op(_text(op.get("say"), f"ops.{name}.say", 600), args, told)
    idle = given.get("idle", [])
    if not isinstance(idle, list) or len(idle) > IDLE:
        raise Unfit(f"idle: a list of at most {IDLE}")
    on = given.get("on", {})
    if not isinstance(on, dict):
        raise Unfit("on: an object is asked for")
    return Definition(
        name=_text(given.get("name"), "name", 80),
        describe=_text(given.get("describe"), "describe"),
        direct=_text(given.get("direct"), "direct", needed=False),
        ops=ops,
        idle=tuple(_done(entry, ops, f"idle[{n}]") for n, entry in enumerate(idle)),
        asking=_done(on["asking"], ops, "on.asking") if "asking" in on else None,
        begin=_done(given["begin"], ops, "begin") if "begin" in given else None,
    )


@dataclasses.dataclass(frozen=True)
class Page:
    """A page: where a browser finds it (from the app's own page), and its definition."""

    url: str
    definition: Definition


# ---- pages written in a conversation

FILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\.(html|js|mjs|css|json|svg|txt)")
NOTES = "notes.md"  # the draft's own, beside the page's files
TYPES = {
    "html": "text/html",
    "js": "text/javascript",
    "mjs": "text/javascript",
    "css": "text/css",
    "json": "application/json",
    "svg": "image/svg+xml",
    "txt": "text/plain",
}
FILES, SIZE = 40, 400_000  # files of a page, and characters of one, at most
LIB = Path(__file__).parent / "web" / "lib"  # what the web build puts there for any page to load (three.js)
START = HERE / "room"  # the page a draft begins as: the one the app comes with

SHOWN = re.compile(r"[1-9][0-9]{0,5}")  # a copy shown, by its number

# What a page written in a conversation may do, as its browser is told with each of its files: load and reach what
# lies at its own origin, and nothing else anywhere. No workers: one that stays (a service worker) would answer for
# the origin's addresses itself, without this. No connections between browsers either, which ask servers elsewhere
# the way.
POLICY = "; ".join(
    [
        "default-src 'none'",
        "script-src 'self' 'unsafe-inline'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "media-src 'self' data: blob:",
        "connect-src 'self'",
        "worker-src 'none'",
        "webrtc 'block'",
        "base-uri 'none'",
        "form-action 'none'",
    ]
)


class Shelf:
    """Where the pages written in conversations are kept (the directory ``root``), and where a browser finds them
    (``origin``: another than the app's page's, served by ``app``)."""

    def __init__(self, root: str | Path, origin: str) -> None:
        self.root, self.origin = Path(root).resolve(), origin.rstrip("/")
        self.root.mkdir(parents=True, exist_ok=True)
        key = self.root / "key"
        if not key.is_file():
            key.write_text(secrets.token_hex(32))
        self.key = key.read_text().strip()

    def of(self, room: str) -> Path:
        """A conversation's own directory: not by the room's name, which is what lets someone into the conversation
        (the page is told its own address), nor by anything worked out from the name alone: every page given out
        here may ask for any other's files, by their address."""
        return self.root / hashlib.sha256(f"{self.key}/{room}".encode()).hexdigest()[:24]

    def draft(self, room: str) -> Draft:
        return Draft(self, room)

    async def _give(self, request: web.Request) -> web.StreamResponse:
        room, shown, name = (request.match_info[key] for key in ("room", "shown", "name"))
        if not re.fullmatch(r"[0-9a-f]{24}", room) or not SHOWN.fullmatch(shown) or not FILE.fullmatch(name):
            raise web.HTTPNotFound
        return self._file(self.root / room / shown / name)

    async def _common(self, request: web.Request) -> web.StreamResponse:
        room, name = request.match_info["room"], request.match_info["name"]
        if not re.fullmatch(r"[0-9a-f]{24}", room) or not re.fullmatch(r"[a-z0-9]+(\.[a-z0-9]+)*\.js", name):
            raise web.HTTPNotFound
        return self._file(LIB / name if "lib" in request.match_info else HERE / name)

    def _file(self, path: Path) -> web.StreamResponse:
        if not path.is_file() or path.resolve() != path:  # (nothing that leads elsewhere: a link)
            raise web.HTTPNotFound
        headers = {
            "Content-Type": f"{TYPES[path.suffix[1:]]}; charset=utf-8",
            "Content-Security-Policy": POLICY,
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-cache",
        }
        return web.FileResponse(path, headers=headers)

    def app(self) -> web.Application:
        """What answers at ``origin``: the files of the pages shown, and what any of them may load, which lies
        beside a page there as it does beside the app's own (``../stage.js``, ``../lib/``). Nothing is taken there,
        and nothing else given."""
        app = web.Application()
        app.add_routes(
            [
                web.get("/{room}/{name:stage\\.js}", self._common),
                web.get("/{room}/{lib:lib}/{name}", self._common),
                web.get("/{room}/{shown}/{name}", self._give),
            ]
        )
        return app


def _start() -> dict[str, str]:
    """The files of the page a draft begins as, its notes with them."""
    return {path.name: path.read_text() for path in sorted(START.iterdir()) if path.is_file() and (FILE.fullmatch(path.name) or path.name == NOTES)}


class Draft:
    """A conversation's page as it is being written: files, put or changed one at a time, and shown when asked
    (``show``), each time as a copy with an address of its own, which stays as it was whatever is written after.
    ``notes.md`` is the draft's too, and is neither copied nor given out: what whoever writes the page keeps for
    whoever goes on with it."""

    def __init__(self, shelf: Shelf, room: str) -> None:
        self.shelf, self.home = shelf, shelf.of(room)
        self.dir = self.home / "draft"
        self.busy = asyncio.Lock()  # one thing is done to it at a time: its tools are run beside the event loop

    def names(self, notes: bool = True) -> list[str]:
        """The files there are (``notes`` false: the page's alone)."""
        if not self.dir.is_dir():
            return []
        mine = (path.name for path in self.dir.iterdir() if path.is_file() and not path.is_symlink())
        return sorted(name for name in mine if FILE.fullmatch(name) or (notes and name == NOTES))

    def _path(self, name: object) -> Path:
        if not isinstance(name, str) or not (FILE.fullmatch(name) or name == NOTES):
            raise Unfit(f"{name}: a file's name is a-z, 0-9, _ and -, ending in .{', .'.join(TYPES)} (no directories), or {NOTES}")
        path = self.dir / name
        if path.is_symlink() or self.dir.resolve() != self.dir:  # (nothing that leads elsewhere)
            raise Unfit(f"{name}: not a file of the page's")
        return path

    def read(self, name: object) -> str:
        path = self._path(name)
        if not path.is_file():
            raise Unfit(f"{name}: there is no such file ({', '.join(self.names()) or 'nothing has been written yet'})")
        return path.read_text()

    def write(self, name: object, text: object) -> None:
        path = self._path(name)
        if not isinstance(text, str) or len(text) > SIZE:
            raise Unfit(f"{name}: a file is text, of at most {SIZE} characters")
        if not path.exists() and len(self.names(notes=False)) >= FILES and name != NOTES:
            raise Unfit(f"a page has at most {FILES} files")
        self.dir.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def begin(self) -> None:
        """Nothing written yet: the draft is the page the app comes with, its notes with it, to be changed from there."""
        if self.names(notes=False):
            return
        mine = self.names()
        for name, text in _start().items():
            if name != NOTES or NOTES not in mine:
                self.write(name, text)

    def reset(self) -> None:
        """The draft is the page the app comes with again: whatever was written is gone from it, its notes too. What
        has been shown stays as it was."""
        # Made beside the draft and put in its place whole: whatever lies in the old one goes with it, and the old
        # one stays as it was where the new cannot be made.
        fresh, old = self.home / "draft.new", self.home / "draft.old"
        for left in (fresh, old):
            if left.is_symlink() or left.is_file():
                left.unlink()
            shutil.rmtree(left, ignore_errors=True)
        fresh.mkdir(parents=True)
        for name, text in _start().items():
            (fresh / name).write_text(text)
        if self.dir.is_symlink() or self.dir.exists():
            self.dir.rename(old)
        fresh.rename(self.dir)
        if old.is_symlink():
            old.unlink()
        shutil.rmtree(old, ignore_errors=True)

    def show(self) -> Page:
        """The draft as it is, as a page to show; Unfit, with what is wrong, where it cannot be shown."""
        names = self.names(notes=False)
        for needed in ("definition.json", "index.html"):
            if needed not in names:
                raise Unfit(f"{needed} has not been written")
        try:
            made = definition(json.loads(self.read("definition.json")))
        except ValueError as error:
            raise Unfit(f"definition.json: {error}") from None
        if not re.search(r'<script\s+src=(["\']?)\.\./stage\.js\1\s*>', self.read("index.html")):
            raise Unfit('index.html does not load ../stage.js (<script src="../stage.js"></script>, before the page\'s own scripts)')
        return Page(f"{self.shelf.origin}/{self._copy(names)}/index.html", made)

    def opening(self) -> Page:
        """The page a conversation begins with: the one last shown in it, and in one that has shown none, the page
        the app comes with, copied here as a draft is and shown. Every page in the frame is so one of this shelf's,
        given out at its origin."""
        for shown in range(self._last(), 0, -1):
            try:  # (a copy's definition is written last: one that has it is whole)
                return Page(f"{self.shelf.origin}/{self._at(shown)}/index.html", definition(json.loads(self._kept(shown, "definition.json"))))
            except (ValueError, OSError):  # not whole, or shown by an app that took another definition: the one before
                continue
        # None: the app's own, as a copy, and as the draft where there is none. (A draft there is is left as it is,
        # and is not shown: it is shown when whoever writes it says so.)
        self.begin()
        start = _start()
        names = sorted(name for name in start if name != NOTES)
        return Page(f"{self.shelf.origin}/{self._copy(names, start)}/index.html", definition(json.loads(start["definition.json"])))

    def _last(self) -> int:
        """The number of the copy last shown (0: none has been)."""
        return max((int(path.name) for path in self.home.iterdir() if SHOWN.fullmatch(path.name)), default=0) if self.home.is_dir() else 0

    def _at(self, shown: int) -> str:
        return f"{self.home.name}/{shown}"

    def _kept(self, shown: int, name: str) -> str:
        return (self.home / str(shown) / name).read_text()

    def _copy(self, names: list[str], texts: dict[str, str] | None = None) -> str:
        """The files named, as a copy of their own (the draft's, or with ``texts``, those); where it is, from the origin."""
        shown = 1 + self._last()
        if not SHOWN.fullmatch(str(shown)):
            raise Unfit("this conversation's page has been shown as many times as it can be")
        (self.home / str(shown)).mkdir(parents=True)
        for name in sorted(
            names, key=lambda name: name == "definition.json"
        ):  # the page's files, and nothing else that may lie there; the definition last (opening)
            (self.home / str(shown) / name).write_text(texts[name] if texts else self.read(name))
        return self._at(shown)


class S3Shelf:
    """The pages written in conversations, kept in a bucket (``s3://bucket[/prefix]``) and given out at ``origin`` by
    something else, which reads ``<prefix>shown/`` there and answers with the headers a page is to have (POLICY;
    deploy/terraform/site.tf). The drafts lie beside it (``<prefix>drafts/``), where nothing is given out from."""

    def __init__(self, where: str, origin: str, region: str | None = None, profile: str | None = None, client: Any = None) -> None:
        bucket, _, prefix = where.removeprefix("s3://").partition("/")
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
            raise ValueError(f"not a bucket's name: {bucket!r}")
        if any(not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", part) for part in prefix.strip("/").split("/") if prefix.strip("/")):
            raise ValueError(f"not a prefix for the pages: {prefix!r}")
        self.bucket, self.prefix = bucket, prefix.strip("/") + "/" if prefix.strip("/") else ""
        self.root, self.origin = f"s3://{bucket}/{self.prefix}", origin.rstrip("/")
        self._where, self._client, self._key = (region, profile), client, ""

    @property
    def client(self) -> Any:
        if self._client is None:
            from .aws import session

            region, profile = self._where
            self._client = session(profile).client("s3", region_name=region)
        return self._client

    @property
    def key(self) -> str:
        """What the conversations' directories are named with: made once, and kept in the bucket."""
        if not self._key:
            name = f"{self.prefix}drafts/key"
            try:  # (written only where there is none: of two that begin at once, both go by the one that was first)
                self.client.put_object(Bucket=self.bucket, Key=name, Body=secrets.token_hex(32).encode(), IfNoneMatch="*")
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") not in ("PreconditionFailed", "ConditionalRequestConflict"):
                    raise
            self._key = self.client.get_object(Bucket=self.bucket, Key=name)["Body"].read().decode().strip()
        return self._key

    def of(self, room: str) -> str:
        """A conversation's own name in the bucket: as Shelf.of."""
        return hashlib.sha256(f"{self.key}/{room}".encode()).hexdigest()[:24]

    def draft(self, room: str) -> S3Draft:
        return S3Draft(self, room)


class S3Draft(Draft):
    """A draft in a bucket: ``<prefix>drafts/<room>/`` holds it, and each showing is ``<prefix>shown/<room>/<n>/``,
    with what any page may load beside them (``stage.js``, ``lib/``)."""

    def __init__(self, shelf: S3Shelf, room: str) -> None:
        self.shelf: Any = shelf
        self._room = room
        self.busy = asyncio.Lock()

    @property
    def _home(self) -> str:
        return self.shelf.of(self._room)  # (asked of the bucket once, and not before a page is written)

    @property
    def _mine(self) -> str:
        return f"{self.shelf.prefix}drafts/{self._home}/"

    def _listed(self, prefix: str, delimiter: str = "") -> list[str]:
        """What lies under ``prefix``, each without it (with ``delimiter``: the directories there)."""
        client, found = self.shelf.client, []
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=self.shelf.bucket, Prefix=prefix, Delimiter=delimiter):
            found += [one["Prefix"] for one in page.get("CommonPrefixes", [])] if delimiter else [one["Key"] for one in page.get("Contents", [])]
        return [name.removeprefix(prefix).rstrip("/") for name in found]

    def _put(self, key: str, text: str, name: str) -> None:
        type = "text/markdown" if name == NOTES else TYPES[name.rpartition(".")[2]]
        self.shelf.client.put_object(Bucket=self.shelf.bucket, Key=key, Body=text.encode(), ContentType=f"{type}; charset=utf-8", CacheControl="no-cache")

    def _named(self, name: object) -> str:
        if not isinstance(name, str) or not (FILE.fullmatch(name) or name == NOTES):
            raise Unfit(f"{name}: a file's name is a-z, 0-9, _ and -, ending in .{', .'.join(TYPES)} (no directories), or {NOTES}")
        return name

    def names(self, notes: bool = True) -> list[str]:
        return sorted(name for name in self._listed(self._mine) if FILE.fullmatch(name) or (notes and name == NOTES))

    def read(self, name: object) -> str:
        try:
            return self.shelf.client.get_object(Bucket=self.shelf.bucket, Key=self._mine + self._named(name))["Body"].read().decode()
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") not in ("NoSuchKey", "404"):
                raise
            raise Unfit(f"{name}: there is no such file ({', '.join(self.names()) or 'nothing has been written yet'})") from None

    def write(self, name: object, text: object) -> None:
        name = self._named(name)
        if not isinstance(text, str) or len(text) > SIZE:
            raise Unfit(f"{name}: a file is text, of at most {SIZE} characters")
        mine = self.names(notes=False)
        if name not in mine and len(mine) >= FILES and name != NOTES:
            raise Unfit(f"a page has at most {FILES} files")
        self._put(self._mine + name, text, name)

    def reset(self) -> None:
        # The app's files first, then whatever else lies there is removed: where this stops on its way, the draft
        # has the app's page in it, and files of the old one beside.
        start = _start()
        for name, text in start.items():
            self._put(self._mine + name, text, name)
        for name in self._listed(self._mine):
            if name not in start:
                self.shelf.client.delete_object(Bucket=self.shelf.bucket, Key=self._mine + name)

    def _last(self) -> int:
        return max((int(name) for name in self._listed(f"{self.shelf.prefix}shown/{self._home}/", "/") if SHOWN.fullmatch(name)), default=0)

    def _at(self, shown: int) -> str:
        return f"{self._home}/{shown}"

    def _kept(self, shown: int, name: str) -> str:
        key = f"{self.shelf.prefix}shown/{self._home}/{shown}/{name}"
        try:
            return self.shelf.client.get_object(Bucket=self.shelf.bucket, Key=key)["Body"].read().decode()
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") not in ("NoSuchKey", "404"):
                raise
            raise Unfit(f"{name}: not in what was shown") from None

    def _copy(self, names: list[str], texts: dict[str, str] | None = None) -> str:
        client, bucket = self.shelf.client, self.shelf.bucket
        home = f"{self.shelf.prefix}shown/{self._home}/"
        shown = 1 + self._last()
        if not SHOWN.fullmatch(str(shown)):
            raise Unfit("this conversation's page has been shown as many times as it can be")
        # What any page may load, beside the showings as it is beside the app's own pages: as this app has it now.
        common = {"stage.js": HERE / "stage.js"} | {f"lib/{path.name}": path for path in (sorted(LIB.glob("*.js")) if LIB.is_dir() else [])}
        for name, path in common.items():
            data = path.read_bytes()
            if not self._same(home + name, data):
                client.put_object(Bucket=bucket, Key=home + name, Body=data, ContentType="text/javascript; charset=utf-8", CacheControl="no-cache")
        for name in sorted(
            names, key=lambda name: name == "definition.json"
        ):  # the page's files, and nothing else that may lie there; the definition last (opening)
            if texts:
                self._put(f"{home}{shown}/{name}", texts[name], name)
            else:
                client.copy_object(Bucket=bucket, Key=f"{home}{shown}/{name}", CopySource={"Bucket": bucket, "Key": self._mine + name})
        return self._at(shown)

    def _same(self, key: str, data: bytes) -> bool:
        try:
            found = self.shelf.client.head_object(Bucket=self.shelf.bucket, Key=key)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") not in ("404", "NoSuchKey", "NotFound"):
                raise
            return False
        return found["ETag"].strip('"') == hashlib.md5(data, usedforsecurity=False).hexdigest()


GUIDE = """# The page in the frame

The person talking with the assistant sees, beside the conversation, a frame with a page in it: the body of the
assistant (a small creature) and the place it lives in. Several people may watch the same conversation, each in a
browser of their own. You can write that page, and change it.

A page is a few files: `definition.json`, which is all the server reads, `index.html`, and whatever scripts and
styles index.html loads by relative address (`<script src="scene.js">`). Write them with write_page_file, a file at
a time (a script of some size in a file of its own, so that a part can be put right later with edit_page_file), and
call show_page when they are all there: only then does anyone see it. What show_page says is wrong, put right and
show again. Nothing comes back from a browser: you are not told of an error in your script, so write with care, and
when the person says that something looks wrong, read the file again and fix it.

Keep `notes.md` beside them (it is not part of the page, and nobody is shown it): what the page is, which file
holds what, what was decided and why, what was asked for and is not done yet. Write it before you first show the
page and bring it up to date whenever you change something. Whoever goes on with the page later, you without what
you remember now or someone else, reads it first and works from it.

## How it runs

The server knows nothing of what the page draws. It keeps the operations done, each with the time it was done, and
sends each to every viewer's page. The page draws whatever it likes from them. Nothing goes back.

The page can load nothing but its own files: no scripts, styles, images or fonts from anywhere else, no fetch to
anywhere else. All it shows is drawn by its own code (canvas, SVG, DOM, WebGL).{three} It fills the frame, which is
wide (17 by 10), from about 340 to 1100 CSS pixels across, and may change size: fill it, and handle resize. Paint
your own background.

index.html is a whole document. It loads `../stage.js` (`<script src="../stage.js"></script>`) before its own
scripts, which gives it:
- `stage.events`: all events so far, oldest first (an array that grows).
- `stage.now()`: the time now in seconds, on the same clock as the events' `at`, the same for every viewer.
- `stage.on(fn)`: `fn(null)` is called once the events so far have arrived (and again if they are all sent again:
  begin from nothing each time), then `fn(event)` for each new one. Start drawing from here.

An event is one of:
- `{ at, kind: "op", name, args, why }`: one of the operations your definition has. `args` is an object with every
  argument. `why` is "begin" (how things are to begin with: no walk, it is there already), "said" (the talk asked
  for it), "whim" (the server chose it while nothing went on) or "asked" (see `on` below).
- `{ at, kind: "app", name: "said", seconds }`: the assistant's voice speaks from `at` for about `seconds`.
- `{ at, kind: "app", name: "hush" }`: the voice was cut off.
- `{ at, kind: "app", name: "heard" }`: a person said something.
- `{ at, kind: "app", name: "asking", on }`: a slow question is being worked on (`on` true), or no longer is.
A page opened late is given every "op" and "asking" there has been at once, and the others only from then on.

## The one rule

What is drawn at time t follows from `stage.events` and t, and from nothing else. Every viewer then sees the same,
and one who opens the page late sees what the others see.
- Work out the state by replaying the events in order. Where something is when it is interrupted on its way is
  where the replay puts it at that event's `at`; it goes on from there.
- Movement takes time: from an event's `at`, at a speed, with easing. An event long past is simply over.
- Nothing that matters may depend on when the page was loaded, on frame counts, or on Math.random. For variety, use
  a number worked out from an event's `at`.
- Before the first event there is a starting state.
- Continuous motion (breathing, flames, water) is a function of `stage.now()`.

## The body

The page is the assistant's body and its place. It talks from wherever it is: while a "said" lasts, its mouth
moves. It is always a little alive: blinking, breathing. Make what it is doing readable at a glance, and moving
between things a pleasure to watch. No labels or words in the picture: the picture says it.

## definition.json

```
{
  "name": "…",          // Japanese: what this is, in a few words
  "describe": "…",      // Japanese, 2 to 4 sentences, for the voice's instructions: what it is, where it lives and what
                        // it can really do there, addressed to it (あなたは…)
  "direct": "…",        // optional, Japanese: for the model that reads the voice's words for something to do, which
                        // words mean which operation ("- 「お茶淹れてくるね」なら do に tea")
  "ops": {              // 1 to 8 operations (a name, of an operation, an argument or an enum's value: a-z, 0-9
                        // and _, beginning with a letter, 32 characters at most; no operation is named "type")
    "<name>": {
      "say": "…",       // Japanese: what it is, for the models that may do it
      "args": {         // 0 to 4, all of them given each time; each one of
        "<arg>": { "type": "string", "enum": ["<name>", …], "description": "…Japanese: what each value is",
                   "words": { "<value>": "English phrase" } },
        "<arg>": { "type": "number", "minimum": 0, "maximum": 1, "description": "…" },
        "<arg>": { "type": "boolean", "description": "…" }
      },
      "told": "…"       // English: the line of the record the voice reads back later, with {arg} filled in (an enum
                        // by its `words`): "the creature went to {to}". Leave it out for what lasts a moment (a face).
    }
  },
  "begin": { "op": "<name>", "args": { … } },                // optional: how things are to begin with
  "idle": [ { "op": "<name>", "args": { … }, "stay": [14, 20] } ],  // what the server may choose, at random, while
                        // nothing goes on, and for how many seconds (least, most; 1 to 3600) before the next: give
                        // four or more of these
  "on": { "asking": { "op": "<name>", "args": { … } } }      // done when a slow question starts: "working on it"
}
```
The server checks an operation's arguments against `args`, and nothing more. Make the operations such that the voice
can say what it means with them (where to go and what to do, a mood, something of the place itself), and draw every
value of every argument."""

_THREE = """ three.js is there to load, the core alone (no add-ons: no OrbitControls, no loaders), as a script
that sets the global `THREE`: `<script src="../lib/three.js"></script>`, before the page's own scripts."""


def guide() -> str:
    """How a page is written, for whoever writes one."""
    return GUIDE.replace("{three}", _THREE if (LIB / "three.js").is_file() else "")


def _draft(context: ToolContext) -> Draft:
    return context.invocation_state["talk"].draft


@tool(context=True)
async def read_page_file(name: str, tool_context: ToolContext) -> str:
    """Read a file of the page.

    Args:
        name: The file's name (index.html, notes.md, ...).
    """
    try:
        draft = _draft(tool_context)
        async with draft.busy:
            return await asyncio.to_thread(draft.read, name)
    except Unfit as error:
        return f"Not read: {error}"


@tool(context=True)
async def write_page_file(name: str, content: str, tool_context: ToolContext) -> str:
    """Write a file of the page, in place of the one of that name if there is one. Nobody sees it until show_page.

    Args:
        name: The file's name: definition.json, index.html, what index.html loads, notes.md.
        content: All of the file.
    """
    draft = _draft(tool_context)
    try:
        async with draft.busy:
            await asyncio.to_thread(draft.write, name, content)
            names = await asyncio.to_thread(draft.names)
    except Unfit as error:
        return f"Not written: {error}"
    tool_context.invocation_state["note"](f"ページを書く（{name}）")
    return f"Written. The files there are: {', '.join(names)}"


@tool(context=True)
async def edit_page_file(name: str, old: str, new: str, tool_context: ToolContext) -> str:
    """Change a part of a file of the page. Nobody sees it until show_page.

    Args:
        name: The file's name.
        old: The part to change, which is in the file exactly once.
        new: What to write in its place.
    """
    draft = _draft(tool_context)
    try:
        async with draft.busy:
            text = await asyncio.to_thread(draft.read, name)
            if not old or text.count(old) != 1:
                return f"Not changed: old is in the file {text.count(old) if old else 0} times (give more of what is around it, so that it is there once)"
            await asyncio.to_thread(draft.write, name, text.replace(old, new))
    except Unfit as error:
        return f"Not changed: {error}"
    tool_context.invocation_state["note"](f"ページを直す（{name}）")
    return "Changed."


@tool(context=True)
async def reset_page(tool_context: ToolContext) -> str:
    """Put the page back to the one the app comes with (the small room and the round creature): every file of the
    draft is replaced by that page's, notes.md too. Nobody sees it until show_page."""
    draft = _draft(tool_context)
    try:
        async with draft.busy:
            await asyncio.to_thread(draft.reset)
            names = await asyncio.to_thread(draft.names)
    except OSError as error:
        return f"Not put back, and the draft is as it was: {error}"
    except (BotoCoreError, ClientError) as error:  # (in a bucket it is not put back all at once)
        return f"Not put back as a whole: {error}. List and read the draft's files before going on: some may be the app's and some as they were."
    tool_context.invocation_state["note"]("ページを初期の部屋に戻す")
    return f"Put back. What you remember of the files no longer holds: the files there are {', '.join(names)}, as the app comes with them."


@tool(context=True)
async def show_page(tool_context: ToolContext) -> str:
    """Show the page as it is written: the frame of everyone in the conversation changes to it."""
    talk = tool_context.invocation_state["talk"]
    try:
        draft = _draft(tool_context)
        async with draft.busy:
            page = await asyncio.to_thread(draft.show)
    except Unfit as error:
        return f"Not shown: {error}"
    await talk.show(page)
    tool_context.invocation_state["note"](f"ページを見せる（{page.definition.name}）")
    return "Shown: everyone's frame has changed to this page."
