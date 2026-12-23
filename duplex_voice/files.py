"""The files of a conversation: those the people in a room attach to it, and those the expert makes for them.

A ``Store`` keeps the bytes and says where a page uploads and downloads them. ``Local`` is a store in a directory of
this machine, reached through this server's own routes; ``S3`` is one in a bucket, which a page reaches by itself,
at addresses signed here. A page asks the room where to send a file, posts it there as a form, and reads files from
the address it is told: the same steps for any store. ``Files`` is one room's list
of attachments; the expert reads and adds files through it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import mimetypes
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, ClassVar, Protocol

from aiohttp import web
from strands import tool
from strands.types.tools import ToolContext

SIZE = 10 * 1024 * 1024  # bytes of one file, at most
MOST = 50  # files of one room
OFFER = 120.0  # seconds a page has to send a file it offered, and to say it has
SLACK = 64 * 1024  # bytes of a form besides the file in it
READ = 20_000  # characters of a file the expert is given to read
LINK = 3600  # seconds a signed address to read a file is good for, at most (S3): a page asks for another when it opens one
SHOWN = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})  # what a page shows as it is: pictures no script can be in
_TYPE = re.compile(r"[\w.+-]+/[\w.+-]+")
_ID = re.compile(r"[0-9a-f]{16}")


class Refused(Exception):
    """A file is not taken, for the reason given: said to the page that offered it."""


@dataclasses.dataclass(frozen=True)
class Attached:
    """A file put into the conversation, kept in its history where it was (``by``: whose page sent it; "": the expert)."""

    at: float
    id: str
    name: str
    type: str
    size: int
    by: str
    breaks: ClassVar[bool] = True  # what the voice says after it is another turn (Transcript.note)

    def told(self) -> str:
        """As a reader of the transcript is told of it."""
        return f'{self.by or "the expert"} attached a file to the chat: "{self.name}" (id {self.id}, {self.type}, {self.size} bytes)'


class Store(Protocol):
    """Where files are kept, each under a key (``room/id``)."""

    async def put(self, key: str, data: bytes, type: str, name: str) -> None:
        """Keep ``data`` under ``key``."""

    async def get(self, key: str) -> bytes:
        """What is kept under ``key``."""

    def link(self, key: str, type: str, name: str) -> str:
        """Where a page reads it: shown there as it is if it is one of SHOWN, and handed over as a file if not. It
        may be good for a while only: a page asks for it again (``Files.link``) when it is to open the file."""

    def door(self, key: str, type: str, name: str) -> dict:
        """Where a page sends the file that is to be kept under ``key``, of SIZE at most: ``{"url", "fields"}``, to
        be posted as a form with those fields and the file last, as ``file``. Open for OFFER seconds, for one file."""

    async def taken(self, key: str) -> int | None:
        """The file a page sent through ``key``'s door is kept under ``key`` from here on, and nothing more is taken
        there: how long it is. None: nothing has arrived, and the door stays as it was."""

    async def drop(self, key: str) -> None:
        """Nothing is expected under ``key`` any more, and what was kept there is removed."""


def named(name: object) -> str:
    """A file's name as it is kept: no folders, nothing unprintable, not long."""
    plain = "".join(c for c in str(name or "").replace("\\", "/").rsplit("/", 1)[-1] if c.isprintable()).strip()
    return plain[-100:] or "file"


def typed(type: object, name: str) -> str:
    """What a file is, as its page says, or as its name does."""
    given = str(type or "").split(";")[0].strip().lower()
    return given if _TYPE.fullmatch(given) else mimetypes.guess_type(name)[0] or "application/octet-stream"


class Local:
    """A directory: each file as ``room/id``, and beside it what it is and what it is called (``id.json``).

    A page reads and sends through this server (``routes``). It may send one file for each ``door`` it was given,
    within OFFER seconds; a file that arrives after its door was withdrawn (``drop``) is not kept."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        # A key a page was given a door for -> [type, name, until when, whether a file has begun to arrive].
        self.expected: dict[str, list] = {}

    def _path(self, key: str) -> Path:
        room, _, one = key.partition("/")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", room) or not _ID.fullmatch(one):
            raise KeyError(key)
        return self.root / room / one

    def _write(self, key: str, data: bytes, type: str, name: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.with_suffix(".json").write_text(json.dumps({"type": type, "name": name}, ensure_ascii=False), encoding="utf-8")

    async def put(self, key: str, data: bytes, type: str, name: str) -> None:
        await asyncio.to_thread(self._write, key, data, type, name)

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(self._path(key).read_bytes)

    async def taken(self, key: str) -> int | None:
        try:
            size = self._path(key).stat().st_size
        except (KeyError, FileNotFoundError):
            return None
        self.expected.pop(key, None)
        return size

    async def drop(self, key: str) -> None:
        self.expected.pop(key, None)
        self._remove(key)

    def _remove(self, key: str) -> None:
        path = self._path(key)
        path.unlink(missing_ok=True)
        path.with_suffix(".json").unlink(missing_ok=True)

    def link(self, key: str, type: str, name: str) -> str:
        return f"files/{key}"

    def door(self, key: str, type: str, name: str) -> dict:
        self._path(key)
        self.expected[key] = [type, name, time.monotonic() + OFFER, False]
        return {"url": f"files/{key}", "fields": {}}

    # ---- this server's doors

    async def _take(self, request: web.Request) -> web.Response:
        key = f"{request.match_info['room']}/{request.match_info['id']}"
        door = self.expected.get(key)
        if door is None or door[3] or time.monotonic() > door[2]:
            raise web.HTTPForbidden(text="no file is expected here")
        door[3] = True  # once
        # The whole form is of a known length, and no longer than a file may be: nothing is read of one that is not.
        if request.content_length is None:
            raise web.HTTPLengthRequired
        if request.content_length > SIZE + SLACK:
            raise web.HTTPRequestEntityTooLarge(max_size=SIZE, actual_size=request.content_length)
        # The form has the file and nothing else (``door`` asks for no fields): anything before it is refused unread.
        part = await (await request.multipart()).next()
        if part is None or getattr(part, "name", None) != "file":
            raise web.HTTPBadRequest(text="the form's one field is the file")
        data = bytearray()
        while chunk := await part.read_chunk():  # type: ignore[union-attr]
            data += chunk
            if len(data) > SIZE:
                raise web.HTTPRequestEntityTooLarge(max_size=SIZE, actual_size=len(data))
        # Withdrawn while it was arriving (the offer ran out, the conversation ended): not kept.
        if self.expected.get(key) is not door:
            raise web.HTTPGone
        await asyncio.to_thread(self._write, key, bytes(data), door[0], door[1])
        if self.expected.get(key) is not door:
            self._remove(key)
            raise web.HTTPGone
        return web.Response(status=204)

    async def _give(self, request: web.Request) -> web.StreamResponse:
        try:
            path = self._path(f"{request.match_info['room']}/{request.match_info['id']}")
            about = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        except (KeyError, FileNotFoundError, ValueError):
            raise web.HTTPNotFound from None
        # Shown in the page only if it is a picture; anything else is handed over as a file, whatever it says it is:
        # a page of someone's own, opened from here, would act as this server's.
        shown = about["type"] in SHOWN
        return web.FileResponse(
            path,
            headers={
                "Content-Type": about["type"] if shown else "application/octet-stream",
                "Content-Disposition": f"{'inline' if shown else 'attachment'}; filename*=UTF-8''{_quoted(about['name'])}",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=3600",
            },
        )

    def routes(self) -> list[web.RouteDef]:
        return [web.get("/files/{room}/{id}", self._give), web.post("/files/{room}/{id}", self._take)]


def _quoted(name: str) -> str:
    from urllib.parse import quote

    return quote(name, safe="")


class S3:
    """A bucket: each file as ``<prefix>kept/room/id``.

    A page sends and reads at S3 itself, at addresses signed here: one to post a form to (good for OFFER seconds,
    for a file of the type offered and of SIZE at most), and one to read from (good for LINK seconds, and no longer
    than the credentials that signed it: a page asks for a new one each time it opens a file). What a page sends arrives under ``<prefix>incoming/``, and is moved to
    ``kept/`` when the page says it has sent it (``taken``): the address to post to can be used again while it
    lasts, and what is posted then changes nothing that is kept. Nothing here removes what a door let in and nobody
    took: the bucket does (a lifecycle rule on ``incoming/``)."""

    def __init__(self, bucket: str, prefix: str = "", region: str | None = None, profile: str | None = None, client: Any = None) -> None:
        self.bucket, self.prefix = bucket, prefix.strip("/") + "/" if prefix.strip("/") else ""
        self._where, self._client = (region, profile), client

    @classmethod
    def at(cls, where: str, region: str | None = None, profile: str | None = None) -> S3:
        """``s3://bucket`` or ``s3://bucket/prefix``."""
        bucket, _, prefix = where.removeprefix("s3://").partition("/")
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
            raise ValueError(f"not a bucket's name: {bucket!r}")
        # (A browser reads "a/../b" as "b", and asks for another address than the one that was signed.)
        if any(not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", part) for part in prefix.strip("/").split("/") if prefix.strip("/")):
            raise ValueError(f"not a prefix for the files: {prefix!r}")
        return cls(bucket, prefix, region, profile)

    @property
    def client(self) -> Any:
        if self._client is None:
            from botocore.config import Config

            from .aws import session

            # Signed as S3 asks of every region (SigV4), and for the bucket's own name in its region: an address a
            # browser is sent on from, it does not post a form to.
            region, profile = self._where
            self._client = session(profile).client(
                "s3", region_name=region, config=Config(signature_version="s3v4", s3={"addressing_style": "virtual", "us_east_1_regional_endpoint": "regional"})
            )
        return self._client

    @property
    def origin(self) -> str:
        """Where a page posts to and reads from: the bucket's own, as the addresses signed here have it."""
        from urllib.parse import urlsplit

        signed = urlsplit(self.client.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": "x"}))
        if not (signed.hostname or "").startswith(f"{self.bucket}.s3"):  # (a name with dots in it is not given a host of its own)
            raise ValueError(f"the bucket {self.bucket} has no address of its own (it is reached at {signed.netloc}, which is every bucket's)")
        return f"{signed.scheme}://{signed.netloc}"

    def _name(self, key: str, incoming: bool = False) -> str:
        room, _, one = key.partition("/")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", room) or not _ID.fullmatch(one):
            raise KeyError(key)
        return f"{self.prefix}{'incoming' if incoming else 'kept'}/{key}"

    async def put(self, key: str, data: bytes, type: str, name: str) -> None:
        await asyncio.to_thread(self.client.put_object, Bucket=self.bucket, Key=self._name(key), Body=data, ContentType=type)

    async def get(self, key: str) -> bytes:
        def read() -> bytes:
            return self.client.get_object(Bucket=self.bucket, Key=self._name(key))["Body"].read()

        return await asyncio.to_thread(read)

    def link(self, key: str, type: str, name: str) -> str:
        # What it is shown as is said in the address, and so signed with it: a picture as a picture, anything else
        # as a file to keep, whatever was said of it when it was sent.
        shown = type in SHOWN
        return self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": self._name(key),
                "ResponseContentType": type if shown else "application/octet-stream",
                "ResponseContentDisposition": f"{'inline' if shown else 'attachment'}; filename*=UTF-8''{_quoted(name)}",
                "ResponseCacheControl": "private, max-age=3600",
            },
            ExpiresIn=LINK,
        )

    def door(self, key: str, type: str, name: str) -> dict:
        signed = self.client.generate_presigned_post(
            self.bucket,
            self._name(key, incoming=True),
            Fields={"Content-Type": type},
            Conditions=[{"Content-Type": type}, ["content-length-range", 1, SIZE]],
            ExpiresIn=int(OFFER),
        )
        return {"url": signed["url"], "fields": signed["fields"]}

    async def taken(self, key: str) -> int | None:
        return await asyncio.to_thread(self._take, key)

    def _take(self, key: str) -> int | None:
        from botocore.exceptions import ClientError

        arrived, kept = self._name(key, incoming=True), self._name(key)
        try:
            found = self.client.head_object(Bucket=self.bucket, Key=arrived)
            # The one that was looked at, and no other sent since: its length is the one answered.
            self.client.copy_object(Bucket=self.bucket, Key=kept, CopySource={"Bucket": self.bucket, "Key": arrived}, CopySourceIfMatch=found["ETag"])
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound", "PreconditionFailed"):
                return None
            raise
        try:
            self.client.delete_object(Bucket=self.bucket, Key=arrived)
        except ClientError as error:  # it is kept all the same; the bucket removes what stays under incoming/
            print(f"  (what was sent for {key} was not removed from where it arrived: {error})", flush=True)
        return int(found["ContentLength"])

    async def drop(self, key: str) -> None:
        for name in (self._name(key, incoming=True), self._name(key)):
            await asyncio.to_thread(self.client.delete_object, Bucket=self.bucket, Key=name)


class Files:
    """One room's attachments: the list of them, and the two ways one is added (a page offers and sends it; the expert
    makes it).

    ``told(file)`` is called when a file has been added: the room records it in its history and tells the pages.
    A page's offer holds one of the room's MOST places for OFFER seconds; unused, the place is free again and
    whatever was sent for it is removed."""

    def __init__(self, store: Store, room: str, told: Callable[[Attached], Awaitable[None]]) -> None:
        self.store, self.room, self.told = store, room, told
        self.kept: dict[str, Attached] = {}
        self.offered: dict[str, tuple[str, str, str, float]] = {}  # an id a page was given a door for -> (name, type, by, until when)
        self.adding = 0  # files being added that are not kept yet: each has its place
        self.taking: set[str] = set()  # ids whose file is being taken in just now (``sent``): by one at a time

    def _key(self, one: str) -> str:
        return f"{self.room}/{one}"

    async def _lapse(self, every: bool = False) -> None:
        """The offers that ran out (or ``every`` one) are withdrawn."""
        now = time.monotonic()
        gone = [one for one, (*_, until) in self.offered.items() if every or until < now]
        for one in gone:  # (all of them before anything is waited for: another may be doing the same)
            del self.offered[one]
        for one in gone:
            await self._drop(one)

    async def _drop(self, one: str) -> None:
        try:
            await self.store.drop(self._key(one))
        except Exception as error:  # noqa: BLE001 - whatever the store could not do: nothing else waits on it
            print(f"  (what was sent for {self._key(one)} was not removed: {error})", flush=True)

    async def close(self) -> None:
        """The conversation is over: nothing more is expected from its pages."""
        await self._lapse(every=True)

    async def _room_for_more(self) -> None:
        await self._lapse()
        if len(self.kept) + len(self.offered) + self.adding >= MOST:
            raise Refused(f"この会話に添付できるのは {MOST} 件まで")

    def shown(self, file: Attached) -> dict:
        """A file as the pages are told of it, with where to read it."""
        return {
            "id": file.id,
            "name": file.name,
            "mime": file.type,
            "size": file.size,
            "by": file.by,
            "url": self.store.link(self._key(file.id), file.type, file.name),
        }

    def link(self, one: object) -> str | None:
        """Where a page reads a file of the conversation, as of now (an address it was given earlier may have run
        out); None: there is no such file."""
        file = self.kept.get(one) if isinstance(one, str) else None
        return self.store.link(self._key(file.id), file.type, file.name) if file else None

    async def offer(self, name: object, type: object, size: object, by: str) -> dict:
        """A page has a file to attach: where it sends it (``{"id", "url", "fields"}``). Raises ``Refused``."""
        if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= SIZE:
            raise Refused(f"添付できるのは 1 件 {SIZE >> 20} MB まで")
        await self._room_for_more()
        one, name = uuid.uuid4().hex[:16], named(name)
        type = typed(type, name)
        try:
            door = self.store.door(self._key(one), type, name)
        except Exception as error:  # the store could not say where (its credentials, say)
            print(f"  (no address to send {name!r} to: {error})", flush=True)
            raise Refused("ファイルの送り先を用意できなかった") from error
        self.offered[one] = (name, type, by, time.monotonic() + OFFER)
        return {"id": one, **door}

    async def sent(self, one: object) -> Attached | None:
        """The page says it has sent what it offered: if it is there, it is in the conversation from here on. If it
        is not, the offer stands until it runs out."""
        await self._lapse()
        if not isinstance(one, str) or one not in self.offered or one in self.taking:
            return None
        self.taking.add(one)  # (said twice at once, it is taken in once)
        try:
            size = await self.store.taken(self._key(one))
        except Exception as error:  # noqa: BLE001 - the store could not be asked: the offer stands, the page is told it did not arrive
            print(f"  (what was sent for {self._key(one)} could not be taken in: {error})", flush=True)
            return None
        finally:
            self.taking.discard(one)
        if size is None:
            return None
        if one not in self.offered or size > SIZE:  # (withdrawn while it was looked for)
            self.offered.pop(one, None)
            await self._drop(one)
            return None
        name, type, by, _ = self.offered.pop(one)
        return await self._keep(one, name, type, by, size)

    async def add(self, name: str, data: bytes, type: str = "", by: str = "") -> Attached:
        """A file made here (by the expert) is attached. Raises ``Refused``."""
        if not 0 < len(data) <= SIZE:
            raise Refused(f"添付できるのは 1 件 {SIZE >> 20} MB まで")
        await self._room_for_more()
        self.adding += 1  # (nothing is waited for between finding room and taking it)
        try:
            one, name = uuid.uuid4().hex[:16], named(name)
            type = typed(type, name)
            await self.store.put(self._key(one), data, type, name)
            return await self._keep(one, name, type, by, len(data))
        finally:
            self.adding -= 1

    async def _keep(self, one: str, name: str, type: str, by: str, size: int) -> Attached:
        file = self.kept[one] = Attached(time.monotonic(), one, name, type, size, by)
        await self.told(file)
        return file

    async def read(self, one: str) -> tuple[Attached, bytes]:
        """A file of the conversation, by its id. Raises ``KeyError``."""
        file = self.kept[one.strip()]
        return file, await self.store.get(self._key(file.id))


# ---- for the expert


def _files(context: ToolContext) -> Files:
    return context.invocation_state["talk"].files


@tool(context=True)
async def read_file(id: str, tool_context: ToolContext) -> Any:
    """会話に添付されたファイルを読む。テキストは本文、画像は画像そのものが返る。それ以外の形式は run_script で処理する。

    Args:
        id: ファイルの id。書き起こしの event に書かれている。
    """
    try:
        file, data = await _files(tool_context).read(id)
    except (KeyError, FileNotFoundError):
        return f"そのファイルはない: {id}"
    tool_context.invocation_state["note"](f"ファイルを読む: {file.name}")
    if file.type in SHOWN:
        return {"status": "success", "content": [{"image": {"format": file.type.split("/")[1], "source": {"bytes": data}}}]}
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return f"テキストではない（{file.type}、{file.size} バイト）。中身は run_script で調べる。"
    return text if len(text) <= READ else f"{text[:READ]}\n\n（全 {len(text)} 字のうち最初の {READ} 字。残りは run_script で読む）"


@tool(context=True)
async def attach_file(name: str, tool_context: ToolContext, text: str | None = None, path: str | None = None) -> str:
    """ファイルを会話に添付する。相手は見たりダウンロードしたりできる。中身は text か path のどちらか一方で渡す。

    Args:
        name: 拡張子つきのファイル名。
        text: ファイルの中身（Markdown、CSV、コードなどのテキスト）。
        path: run_script の結果に出たファイルのパス（out/1/plot.png など）。画像などテキストでないものはこちらで渡す。
    """
    from .sandbox import Failed  # (it takes its limits from here)

    state = tool_context.invocation_state
    if (text is None) == (path is None):
        return "text か path のどちらか一方を渡す。"
    if path is None:
        data = str(text).encode("utf-8")
    elif not state["talk"].sandbox:
        return "スクリプトの実行環境がない。text で渡す。"
    else:
        try:
            data = await state["talk"].sandbox.fetch(path.strip().removeprefix("./"))
        except Failed as failed:
            return f"添付できなかった: {failed}"
    try:
        file = await _files(tool_context).add(name, data)
    except Refused as refused:
        return f"添付できなかった: {refused}"
    state["note"](f"ファイルを添付: {file.name}")
    return f"添付した: {file.name}（id {file.id}）"
