"""What is played, and what is not, when the voice is cut in on."""

import asyncio
from typing import Any

import numpy as np
from test_session import Socket, begun, opened  # noqa: F401 - a fixture

from duplex_voice.room.playback import FRAME
from duplex_voice.room.session import Session

LOUD, QUIET = (np.full(480, 8000, dtype="<i2").tobytes(), bytes(960))  # 20 ms of a microphone


class Reader:
    """Stands in for VOICEVOX: each piece is two chunks, the second given only once it is let go on."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.go_on = asyncio.Event()
        self.broken: set[str] = set()

    async def stream(self, piece: str, speaker: int):
        self.asked.append(piece)
        yield np.zeros(480, dtype=np.float32)
        await self.go_on.wait()
        if piece in self.broken:
            raise RuntimeError("no voice")
        yield np.zeros(480, dtype=np.float32)


def voice(socket: Socket) -> int:
    """How much of the voice a page was sent, in chunks of 20 ms."""
    return sum(len(data) for data in socket.got if isinstance(data, bytes)) // 960


def marks(socket: Socket) -> list[tuple[int, bool]]:
    return [(event["id"], event.get("end", False)) for event in socket.got if isinstance(event, dict) and event.get("type") == "voice.unit"]


def clears(socket: Socket) -> int:
    return socket.got.count({"type": "clear"})


async def until(what) -> None:
    async with asyncio.timeout(2):
        while not what():
            await asyncio.sleep(0)


async def read_by(reader: Reader) -> tuple[Session, Socket, asyncio.Future]:
    """A conversation whose voice is another's reading of what the model writes."""
    session, socket = await begun(tts=reader)
    return session, socket, session.spawn(session.playback.read())


def test_what_is_being_read_out_is_put_down_when_cut_in_on_and_what_comes_after_is_read(opened):  # noqa: F811
    async def run():
        reader = Reader()
        session, socket, _ = await read_by(reader)
        await session.saying("ひとつめの文です。ふたつめの文です。")
        await session.saying("つぎの発言です。")
        await until(lambda: voice(socket) == 1)
        await session.playback.hush()
        assert not session.playing()  # though what was being read has not been given up yet
        reader.go_on.set()
        await session.saying("そのあとの発言です。")
        await until(lambda: voice(socket) == 3)
        await until(lambda: len(marks(socket)) == 3)
        # The rest of the piece, the piece after it and the thing said next are gone, and the first is not said to be over.
        assert reader.asked == ["ひとつめの文です。", "そのあとの発言です。"]
        assert marks(socket) == [(1, False), (2, False), (2, True)] and clears(socket) == 1

    asyncio.run(run())


def test_what_cannot_be_read_is_passed_over_and_the_rest_is_read(opened):  # noqa: F811
    async def run():
        reader = Reader()
        reader.go_on.set()
        reader.broken.add("ひとつめの文です。")
        session, socket, _ = await read_by(reader)
        await session.saying("ひとつめの文です。ふたつめの文です。")
        await until(lambda: (1, True) in marks(socket))
        assert reader.asked == ["ひとつめの文です。", "ふたつめの文です。"] and voice(socket) == 3

    asyncio.run(run())


def test_words_cut_in_on_while_the_pages_are_told_of_them_are_not_read_out(opened):  # noqa: F811
    async def run():
        reader = Reader()
        session, _, _ = await read_by(reader)
        send = session.room.send_json

        async def cut_in(data: dict, to: Any = None) -> None:
            if data["type"] == "session.output_transcript.delta":
                session.room.send_json = send  # type: ignore[method-assign]
                await session.playback.hush()
            await send(data, to)

        session.room.send_json = cut_in  # type: ignore[method-assign]
        await session.saying("言いかけたことです。")
        assert not session.playing()  # nothing is waiting for the reader, who has not looked yet
        await asyncio.sleep(0.02)
        assert reader.asked == []

    asyncio.run(run())


def test_a_piece_that_waited_its_turn_is_not_played_once_the_voice_is_cut_in_on(opened):  # noqa: F811
    async def run():
        session, socket = await begun()
        waiting: list[asyncio.Future] = []

        def meanwhile() -> None:  # as the first frame goes out: another piece comes, and then somebody cuts in
            socket.on_bytes = None
            waiting.append(asyncio.ensure_future(session.voice(bytes(960), "b")))
            waiting.append(asyncio.ensure_future(session.playback.hush()))

        socket.on_bytes = meanwhile
        await session.voice(bytes(FRAME * 3), "a")
        await until(lambda: len(waiting) == 2)
        await asyncio.gather(*waiting)
        await session.voice(bytes(960), "c")
        await until(lambda: socket.got[-1] == bytes(960))
        assert voice(socket) < (FRAME * 3 + 960) // 960
        assert marks(socket) == [(1, False), (2, False)]  # b has no mark: only a, and c after it

    asyncio.run(run())


def test_a_short_sound_leaves_the_voice_be_and_one_that_lasts_puts_it_down(opened):  # noqa: F811
    async def run():
        session, socket = await begun()
        a = session.members[0]
        session.give(a)
        await session.voice(bytes(48000 * 5), "a")
        for frame in [LOUD] * 20 + [QUIET] * 25:  # 0.4 s: an "うん"
            await session.hear(a, frame)
        assert not await session.interrupted()  # nor does the model's stopping at it
        assert clears(socket) == 0 and session.playing()
        for frame in [LOUD] * 40:  # 0.8 s
            await session.hear(a, frame)
        await until(lambda: clears(socket) == 1)
        assert not session.playing()
        for frame in [LOUD] * 40:  # the same sound, going on over nothing
            await session.hear(a, frame)
        await asyncio.sleep(0.01)
        assert clears(socket) == 1

    asyncio.run(run())


def test_words_heard_over_the_voice_put_it_down_and_a_word_of_listening_does_not(opened):  # noqa: F811
    async def run():
        session, socket = await begun()
        await session.voice(bytes(48000 * 5), "a")
        await session.heard("うんうん")
        await asyncio.sleep(0.01)
        assert clears(socket) == 0 and session.playing()
        await session.heard("ちょっと待ってください")
        await until(lambda: clears(socket) == 1)
        assert not session.playing()

    asyncio.run(run())


def test_the_voice_is_no_longer_playing_once_the_pages_have_played_all_there_is(opened):  # noqa: F811
    async def run():
        session, _ = await begun()
        await session.saying("やあ", unit="a")
        await session.voice(bytes(48000 * 5), "a")
        await session.voice_over("a")
        session.playback.played({"type": "played", "id": 1, "done": False})
        assert session.playing()  # five seconds of it, as far as can be told from here
        session.playback.played({"type": "played", "id": 1, "done": True})
        assert not session.playing()

    asyncio.run(run())
