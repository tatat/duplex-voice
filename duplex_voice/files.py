"""The files of a conversation: those the people in a room attach to it, and those the expert makes for them.

A ``Store`` keeps the bytes and says where a page uploads and downloads them. ``Local`` is a store in a directory of
this machine, reached through this server's own routes. A page asks the room where to send a file, posts it there
as a form, and reads files from the address it is told: the same steps for any store. ``Files`` is one room's list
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

    async def size(self, key: str) -> int | None:
        """How long what is kept under ``key`` is; None: nothing is."""

    def link(self, key: str) -> str:
        """Where a page reads it."""

    def door(self, key: str, type: str, name: str) -> dict:
        """Where a page sends the file that is to be kept under ``key``, of SIZE at most: ``{"url", "fields"}``, to
        be posted as a form with those fields and the file last, as ``file``. Open for OFFER seconds, for one file."""

    def shut(self, key: str) -> None:
        """The file sent for ``key`` has been taken into the conversation: nothing more is taken there."""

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

    def shut(self, key: str) -> None:
        self.expected.pop(key, None)

    async def drop(self, key: str) -> None:
        self.expected.pop(key, None)
        self._remove(key)

    def _remove(self, key: str) -> None:
        path = self._path(key)
        path.unlink(missing_ok=True)
        path.with_suffix(".json").unlink(missing_ok=True)

    async def size(self, key: str) -> int | None:
        try:
            return self._path(key).stat().st_size
        except (KeyError, FileNotFoundError):
            return None

    def link(self, key: str) -> str:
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

    def _key(self, one: str) -> str:
        return f"{self.room}/{one}"

    async def _lapse(self, every: bool = False) -> None:
        """The offers that ran out (or ``every`` one) are withdrawn."""
        now = time.monotonic()
        for one in [one for one, (*_, until) in self.offered.items() if every or until < now]:
            del self.offered[one]
            await self.store.drop(self._key(one))

    async def close(self) -> None:
        """The conversation is over: nothing more is expected from its pages."""
        await self._lapse(every=True)

    async def _room_for_more(self) -> None:
        await self._lapse()
        if len(self.kept) + len(self.offered) + self.adding >= MOST:
            raise Refused(f"この会話に添付できるのは {MOST} 件まで")

    def shown(self, file: Attached) -> dict:
        """A file as the pages are told of it, with where to read it."""
        return {"id": file.id, "name": file.name, "mime": file.type, "size": file.size, "by": file.by, "url": self.store.link(self._key(file.id))}

    async def offer(self, name: object, type: object, size: object, by: str) -> dict:
        """A page has a file to attach: where it sends it (``{"id", "url", "fields"}``). Raises ``Refused``."""
        if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= SIZE:
            raise Refused(f"添付できるのは 1 件 {SIZE >> 20} MB まで")
        await self._room_for_more()
        one, name = uuid.uuid4().hex[:16], named(name)
        type = typed(type, name)
        self.offered[one] = (name, type, by, time.monotonic() + OFFER)
        return {"id": one, **self.store.door(self._key(one), type, name)}

    async def sent(self, one: object) -> Attached | None:
        """The page says it has sent what it offered: if it is there, it is in the conversation from here on. If it
        is not, the offer stands until it runs out."""
        await self._lapse()
        if not isinstance(one, str) or one not in self.offered:
            return None
        size = await self.store.size(self._key(one))
        if size is None or one not in self.offered:  # (withdrawn while it was looked for)
            return None
        name, type, by, _ = self.offered.pop(one)
        if size > SIZE:
            await self.store.drop(self._key(one))
            return None
        self.store.shut(self._key(one))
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
        path: run_script が out/ の下に作ったファイルのパス（out/plot.png など）。画像などテキストでないものはこちらで渡す。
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
