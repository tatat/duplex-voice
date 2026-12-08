"""A room's pages: what everyone is told, what waits for a page that is still coming in, and a page that is slow."""

import asyncio
import json
from typing import Any, cast

from duplex_voice.nova import rooms
from duplex_voice.nova.rooms import Participant, Room


class Socket:
    """Stands in for a page's WebSocket: keeps what it is sent. ``stuck``: nothing gets through until it is set."""

    def __init__(self):
        self.closed, self.got = False, []
        self.through = asyncio.Event()
        self.through.set()

    async def send_str(self, data):
        await self.through.wait()
        self.got.append(json.loads(data))

    async def send_bytes(self, data):
        await self.through.wait()
        self.got.append(data)

    async def close(self):
        self.closed = True


def room_of(*names: str) -> tuple[Room, list[Participant], list[Socket]]:
    """A room with a page for each name, and the sockets of those pages."""
    room, sockets = Room("r"), [Socket() for _ in names]
    room.members.extend(Participant(cast(Any, socket), name) for socket, name in zip(sockets, names, strict=True))
    return room, room.members, sockets


async def written(*pages: Participant) -> None:
    """Until everything told to the pages has been written to them."""
    async with asyncio.timeout(2):
        while any(page.outbox or page.waiting for page in pages):
            await asyncio.sleep(0)


def test_everyone_is_told_and_one_named_alone():
    async def run():
        room, (a, b), (to_a, to_b) = room_of("A", "B")
        await room.send_json({"n": 1})
        await room.send_bytes(b"voice")
        await room.send_json({"n": 2}, to=[b])
        await written(a, b)
        assert to_a.got == [{"n": 1}, b"voice"] and to_b.got == [{"n": 1}, b"voice", {"n": 2}]

    asyncio.run(run())


def test_a_page_coming_in_gets_the_talk_so_far_before_what_is_said_meanwhile():
    async def run():
        room, (a, b), (to_a, to_b) = room_of("A", "B")
        b.held = []
        await room.send_json({"said": "now"})  # said while B is being let in
        await room.send_bytes(b"voice")
        await written(a, b)
        assert to_a.got == [{"said": "now"}, b"voice"] and to_b.got == []
        await room.send_json({"history": "so far"}, to=[b])  # what it is given first goes to it at once

        async def meanwhile():
            await room.send_json({"said": "later"})  # and what is said while the held is being handed over

        await asyncio.gather(room.release(b), meanwhile())
        await written(b)
        assert to_b.got == [{"history": "so far"}, {"said": "now"}, b"voice", {"said": "later"}]
        assert b.held is None
        await room.send_json({"said": "last"})
        await written(b)
        assert to_b.got[-1] == {"said": "last"}

    asyncio.run(run())


def test_a_page_that_is_slow_holds_up_nobody_else_and_misses_nothing():
    async def run():
        room, (a, b), (to_a, to_b) = room_of("A", "B")
        to_a.through.clear()  # A's socket takes nothing for now
        async with asyncio.timeout(1):  # the room is not kept waiting by it
            for n in range(20):
                await room.send_json({"n": n})
                await room.send_bytes(b"voice")
        await written(b)
        assert len(to_b.got) == 40 and to_a.got == []
        to_a.through.set()
        await written(a)
        assert to_a.got == to_b.got  # all of it, in the order it was told

    asyncio.run(run())


def test_a_page_that_takes_nothing_is_cut_off_and_kept_nothing_for(monkeypatch):
    async def run():
        monkeypatch.setattr(rooms, "WAITING", 1000)
        cut: list[str] = []
        room, (a, b), (to_a, to_b) = room_of("A", "B")
        a.cut = lambda: cut.append("A")
        to_a.through.clear()
        for _ in range(12):
            await room.send_bytes(bytes(100))
            await asyncio.sleep(0)  # as between two frames of the voice: the pages' writers have their turn
        await written(b)
        assert cut == ["A"] and a.lost and not a.outbox and len(to_b.got) == 12 and not b.lost
        await room.send_bytes(bytes(100))  # and nothing more is kept for it
        assert not a.outbox
        await a.written(0)

    asyncio.run(run())


def test_a_page_told_to_leave_is_written_what_waits_and_then_closed():
    async def run():
        room, (a,), (to_a,) = room_of("A")
        to_a.through.clear()
        await room.send_json({"type": "session.closed"})
        a.leave()
        await room.send_json({"after": "it left"})  # not for it any more
        assert not to_a.closed
        to_a.through.set()
        await a.written(1)
        assert to_a.got == [{"type": "session.closed"}] and to_a.closed

    asyncio.run(run())


def test_voice_that_was_cut_in_on_is_not_written_to_a_page_it_still_waits_for():
    async def run():
        room, (a,), (to_a,) = room_of("A")
        to_a.through.clear()
        await room.send_json({"said": "こんにちは"})
        for _ in range(5):
            await room.send_bytes(bytes(100))
        await room.send_json({"type": "clear"})
        to_a.through.set()
        await written(a)
        assert to_a.got == [{"said": "こんにちは"}, {"type": "clear"}] and a.waiting == 0

    asyncio.run(run())
