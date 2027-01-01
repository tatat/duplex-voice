"""A room's pages: what everyone is told, what waits for a page that is still coming in, and a page that is slow."""

import asyncio
import json
from typing import Any, cast

from duplex_voice.room import rooms
from duplex_voice.room.rooms import Participant, Room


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


def test_a_second_input_is_heard_by_the_others_and_told_nothing():
    async def run():
        room, (a, b, extra), (to_a, to_b, to_extra) = room_of("A", "B", "extra")
        extra.extra = extra.voices = b.voices = True  # (whatever it asks for)
        for one in (a, b, extra):
            room.number(one)
        await room.send_json({"n": 1})
        await room.send_bytes(b"voice")
        room.pass_on(extra, b"frame")
        room.pass_on(a, b"frame")
        await room.send_json({"n": 2}, to=[extra])  # but what is for it alone
        await written(a, b, extra)
        assert room.pages() == [a, b]
        assert to_b.got == [{"n": 1}, b"\0voice", bytes([extra.number, 0]) + b"frame", bytes([a.number, 0]) + b"frame"]
        assert to_a.got == [{"n": 1}, b"voice"] and to_extra.got == [{"n": 2}]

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


def test_a_voice_is_passed_on_to_the_others_who_ask_and_each_frame_says_whose():
    async def run():
        room, (a, b, c), (to_a, to_b, to_c) = room_of("A", "B", "C")
        a.voices = b.voices = True
        for one in (a, b, c):
            room.number(one)
        assert [a.number, b.number, c.number] == [1, 2, 3]
        room.pass_on(a, b"said")
        room.pass_on(c, b"too")
        await room.send_bytes(b"voice")
        await written(a, b, c)
        assert to_a.got == [b"\x03\0too", b"\0voice"]  # not its own (whose it is, that it is samples, and the samples)
        assert to_b.got == [b"\x01\0said", b"\x03\0too", b"\0voice"]
        assert to_c.got == [b"voice"]  # it did not ask: the model's voice, as it always was

    asyncio.run(run())


def test_a_number_let_go_of_is_the_next_ones():
    room, (a, b), _ = room_of("A", "B")
    room.number(a)
    room.number(b)
    room.members.remove(a)
    c = Participant(cast(Any, Socket()), "C")
    room.number(c)
    assert (b.number, c.number) == (2, 1)


def test_a_voice_is_not_kept_for_a_page_that_is_behind_or_still_coming_in():
    async def run():
        room, (a, b, c), (_, to_b, to_c) = room_of("A", "B", "C")
        for one in (a, b, c):
            one.voices = True
            room.number(one)
        c.held = []
        to_b.through.clear()
        frame = bytes(960)  # 20 ms: 25 of them are half a second
        for _ in range(40):
            room.pass_on(a, frame)
        assert b.behind == rooms.BEHIND and c.held == []
        to_b.through.set()
        await written(b)
        assert len(to_b.got) == 25 and b.behind == 0 and to_c.got == []
        room.pass_on(a, frame)  # caught up with: it hears again
        await written(b)
        assert len(to_b.got) == 26

    asyncio.run(run())


def test_cut_in_on_the_models_voice_is_dropped_and_the_others_are_not():
    async def run():
        room, (a, b), (_, to_b) = room_of("A", "B")
        b.voices = True
        room.number(a)
        to_b.through.clear()
        await room.send_bytes(bytes(100))
        room.pass_on(a, b"said")
        await room.send_bytes(bytes(100))
        await room.send_json({"type": "clear"})
        to_b.through.set()
        await written(b)
        assert to_b.got == [b"\x01\0said", {"type": "clear"}] and b.waiting == 0 and b.behind == 0

    asyncio.run(run())


def test_a_voice_goes_packed_to_those_who_take_it_so_from_a_page_that_packs_it_and_as_samples_to_the_rest():
    async def run():
        room, (a, b, c, d), (to_a, to_b, to_c, to_d) = room_of("A", "B", "C", "D")
        for one in (a, b, c, d):
            room.number(one)
        a.packs = True  # A's page sends each frame twice: B takes the packet, C the samples, D neither
        b.voices = b.opus = c.voices = True
        a.voices = a.opus = True
        room.pass_on(a, b"samples")
        room.pass_on(a, b"packet", rooms.OPUS)
        room.pass_on(c, b"samples of C")  # C's page packs nothing: everyone who hears it gets its samples
        await written(a, b, c, d)
        assert to_b.got == [b"\x01\x01packet", b"\x03\0samples of C"]
        assert to_c.got == [b"\x01\0samples"]
        assert to_a.got == [b"\x03\0samples of C"] and to_d.got == []

    asyncio.run(run())
