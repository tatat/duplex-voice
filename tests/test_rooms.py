"""A room's pages: what everyone is told, and what waits for a page that is still coming in."""

import asyncio
from typing import Any, cast

from duplex_voice.nova.rooms import Participant, Room


class Socket:
    """Stands in for a page's WebSocket: keeps what it is sent."""

    def __init__(self):
        self.closed, self.got = False, []

    async def send_json(self, data):
        await asyncio.sleep(0)
        self.got.append(data)

    async def send_bytes(self, data):
        await asyncio.sleep(0)
        self.got.append(data)


def room_of(*names: str) -> tuple[Room, list[Participant], list[Socket]]:
    """A room with a page for each name, and the sockets of those pages."""
    room, sockets = Room("r"), [Socket() for _ in names]
    room.members.extend(Participant(cast(Any, socket), name) for socket, name in zip(sockets, names, strict=True))
    return room, room.members, sockets


def test_everyone_is_told_and_one_named_alone():
    async def run():
        room, (_, b), (to_a, to_b) = room_of("A", "B")
        await room.send_json({"n": 1})
        await room.send_bytes(b"voice")
        await room.send_json({"n": 2}, to=[b])
        assert to_a.got == [{"n": 1}, b"voice"] and to_b.got == [{"n": 1}, b"voice", {"n": 2}]

    asyncio.run(run())


def test_a_page_coming_in_gets_the_talk_so_far_before_what_is_said_meanwhile():
    async def run():
        room, (_, b), (to_a, to_b) = room_of("A", "B")
        b.held = []
        await room.send_json({"said": "now"})  # said while B is being let in
        await room.send_bytes(b"voice")
        assert to_a.got == [{"said": "now"}, b"voice"] and to_b.got == []
        await room.send_json({"history": "so far"}, to=[b])  # what it is given first goes to it at once

        async def meanwhile():
            await room.send_json({"said": "later"})  # and what is said while the held is being handed over

        await asyncio.gather(room.release(b), meanwhile())
        assert to_b.got == [{"history": "so far"}, {"said": "now"}, b"voice", {"said": "later"}]
        assert b.held is None
        await room.send_json({"said": "last"})
        assert to_b.got[-1] == {"said": "last"}

    asyncio.run(run())


def test_a_page_that_has_gone_is_passed_over():
    async def run():
        room, _, (to_a, to_b) = room_of("A", "B")
        to_a.closed = True
        await room.send_json({"n": 1})
        assert to_a.got == [] and to_b.got == [{"n": 1}]

    asyncio.run(run())
