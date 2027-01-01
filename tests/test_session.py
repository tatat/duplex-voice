"""The conversation between its streams: one put in another's place, an answer that could not be given, a voice cut in on."""

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any, cast

import aiohttp
import numpy as np
import pytest
from conftest import room, shelf

from duplex_voice import arguments, character, engines, expert, pages
from duplex_voice.nova import sonic as sonic_module
from duplex_voice.nova import wire
from duplex_voice.room import session as session_module
from duplex_voice.room.opus import Packer
from duplex_voice.room.playback import FRAME
from duplex_voice.room.rooms import Participant, Room
from duplex_voice.room.session import Session
from duplex_voice.speaker import Speaker


class Link:
    """Stands in for a stream to the model: keeps what it is sent, and says nothing until it is closed."""

    def __init__(self, told=None, fail: bool = False):
        self.told, self.fresh, self.role, self.stage = told or [], bool(told), "", ""
        self.whose, self.speaker, self.ended = None, None, 0.0
        self.sent: list[dict] = []
        self.closed, self.fail = False, fail
        self.gone = False
        self._over = asyncio.Event()

    async def send(self, *events: dict) -> None:
        await asyncio.sleep(0)
        if self.fail:
            raise RuntimeError("the stream is gone")
        self.sent += events

    async def events(self):
        await self._over.wait()
        return
        yield  # an async generator, though it yields nothing

    async def close(self) -> None:
        self.closed = True
        self._over.set()


class Socket:
    def __init__(self):
        self.closed, self.got, self.on_bytes = False, [], None

    async def send_str(self, data):
        self.got.append(json.loads(data))

    async def close(self):
        self.closed = True

    async def send_bytes(self, data):
        self.got.append(data)
        if self.on_bytes:
            self.on_bytes()


@pytest.fixture
def opened(monkeypatch, tmp_path):
    """Every stream opened, in order; a second or so each, as in life, shortened."""
    (tmp_path / "index.html").write_text("")
    monkeypatch.setattr(arguments, "WEB", tmp_path)
    links: list[Link] = []

    async def open_(region, profile, told=None):
        await asyncio.sleep(0.01)
        links.append(Link(told))
        return links[-1]

    monkeypatch.setattr(wire, "open", open_)
    return links


def made(room: Room, *flags: str, tts: Any = None) -> Session:
    args = arguments.parse(["--sonic", *flags])
    return Session(room, {}, args, engines.nova_sonic(args, tts), shelf())


async def begun(*flags: str, tts: Any = None) -> tuple[Session, Socket]:
    """A conversation on its first stream, with one page in the room (``tts``: the voice that reads what the model writes)."""
    room, socket = Room("r"), Socket()
    room.members.append(Participant(cast(Any, socket), "A"))
    session = made(room, *flags, tts=tts)
    session.sonic.current = await session.sonic.connect([], "")
    session.sonic.pumps[id(session.sonic.current)] = asyncio.ensure_future(session.sonic.pump(session.sonic.current))
    return session, socket


async def settled(session: Session) -> None:
    """Until what was left to be done beside the conversation has been."""
    while session.loose:
        await asyncio.gather(*session.loose, return_exceptions=True)


def test_two_replacements_at_once_leave_one_stream_open(opened):
    async def run():
        session, _ = await begun()
        assert await asyncio.gather(session.sonic.switch(), session.sonic.switch()) == [True, True]
        await settled(session)
        assert len(opened) == 3 and session.sonic.current is opened[-1]
        assert [link.closed for link in opened] == [True, True, False]  # the one between was let go of too
        assert set(session.sonic.pumps) == {id(session.sonic.current)}

    asyncio.run(run())


def test_a_stream_that_cannot_be_told_how_to_begin_is_closed(opened, monkeypatch):
    async def run():
        session, _ = await begun()
        first = cast(Link, session.sonic.current)

        async def broken(region, profile, told=None):
            opened.append(Link(told, fail=True))
            return opened[-1]

        monkeypatch.setattr(wire, "open", broken)
        with pytest.raises(RuntimeError):
            await session.sonic.switch()
        await settled(session)
        assert opened[-1].closed and session.sonic.current is first and not first.closed

    asyncio.run(run())


def written(link: Link) -> list[str]:
    """What has been put to a stream in writing, as said now."""
    return [event["textInput"]["content"] for event in link.sent if "textInput" in event and event["textInput"]["contentName"].startswith("again-")]


def results(link: Link) -> list[dict]:
    return [json.loads(event["toolResult"]["content"]) for event in link.sent if "toolResult" in event]


def test_an_answer_that_went_with_its_stream_is_brought_to_the_next(opened, monkeypatch):
    async def think(turns, question="", tell=None, talk=None):
        raise AssertionError("asked of the expert again")
        yield

    async def run():
        monkeypatch.setattr(expert, "think", think)
        monkeypatch.setattr(session_module.speech, "HOLD", {})
        session, _ = await begun()
        asked = session.note("user", "富士山の高さって何メートルだっけ")
        session.sonic.opus = {"question": "富士山の高さは", "answer": "3776メートルです。", "after": asked["id"]}
        assert not await session.sonic.switch(calm=True)  # in a quiet moment it waits for the answer to be said
        assert session.sonic.opus and session.sonic.current is opened[0]
        assert await session.sonic.switch()  # made to (the meeting turned on or off, the stream ended)
        assert session.sonic.opus is False
        await asyncio.gather(*session.working)
        link = cast(Link, session.sonic.current)
        # The stream that asked is gone: this one is put the user's question, and is to speak though nobody has spoken to it.
        assert written(link) == ["富士山の高さって何メートルだっけ"] and not link.fresh
        await session.sonic.written(cast(Any, link), {"content": "富士山の高さって何メートルだっけ"})  # its own echo of that: nobody said it
        assert len(session.turns) == 1
        await session.sonic.expert({"toolUseId": "t2", "content": '{"question": "富士山の高さ"}'}, cast(Any, link))
        assert results(link) == [{"answer": "3776メートルです。"}]  # at once, and not asked of the expert again
        assert cast(dict, session.sonic.opus)["after"] == asked["id"] and session.sonic.carried is None

    asyncio.run(run())


def test_an_answer_that_comes_after_its_stream_is_gone_is_brought_to_the_one_there_is(opened, monkeypatch):
    found = asyncio.Event()
    asks: list[str] = []

    async def think(turns, question="", tell=None, talk=None):
        asks.append(question)
        await found.wait()
        yield "3776メートルです。"

    async def run():
        monkeypatch.setattr(expert, "think", think)
        monkeypatch.setattr(session_module.speech, "HOLD", {})
        session, socket = await begun()
        first = cast(Link, session.sonic.current)
        session.note("user", "富士山の高さって何メートルだっけ")
        asking = asyncio.ensure_future(session.sonic.expert({"toolUseId": "t1", "content": '{"question": "富士山の高さは"}'}, cast(Any, first)))
        await asyncio.sleep(0.01)
        assert await session.sonic.switch()  # the stream ended under the question
        found.set()
        await asking
        await asyncio.gather(*session.working)
        link = cast(Link, session.sonic.current)
        assert not results(first) and written(link) == ["富士山の高さって何メートルだっけ"]
        await session.sonic.expert({"toolUseId": "t2", "content": '{"question": "富士山の高さ"}'}, cast(Any, link))
        assert results(link) == [{"answer": "3776メートルです。"}] and asks == ["富士山の高さは"]
        await asyncio.sleep(0.01)
        assert "made to ask again" in str(socket.got)

    asyncio.run(run())


def test_an_answer_brought_to_a_stream_that_does_not_ask_for_it_is_not_another_questions(opened, monkeypatch):
    async def think(turns, question="", tell=None, talk=None):
        yield "8849メートルです。"

    async def run():
        monkeypatch.setattr(expert, "think", think)
        monkeypatch.setattr(session_module.speech, "HOLD", {})
        monkeypatch.setattr(sonic_module, "CARRIED", 0.01)
        session, _ = await begun()
        asked = session.note("user", "富士山の高さって何メートルだっけ")
        await session.sonic.bring({"question": "富士山の高さは", "answer": "3776メートルです。", "after": asked["id"]})
        await asyncio.sleep(0.05)  # it said something else, or nothing
        link = cast(Link, session.sonic.current)
        await session.sonic.expert({"toolUseId": "t3", "content": '{"question": "エベレストの高さは"}'}, cast(Any, link))
        assert results(link) == [{"answer": "8849メートルです。"}]

    asyncio.run(run())


def test_how_a_stream_ended_is_told_with_the_kind_of_error():
    assert session_module.why(ValueError("Invalid input request")) == "ValueError: Invalid input request"
    assert session_module.why(None) == "closed by the model"


def test_an_answer_that_could_not_be_given_is_not_marked_as_given(opened, monkeypatch):
    async def think(turns, question="", tell=None, talk=None):
        yield "3776メートルです。"

    async def run():
        monkeypatch.setattr(expert, "think", think)
        monkeypatch.setattr(session_module.speech, "HOLD", {})
        session, socket = await begun()
        link = cast(Link, session.sonic.current)
        link.fail = True
        with pytest.raises(RuntimeError):
            await session.sonic.expert({"toolUseId": "t1", "content": '{"question": "富士山の高さは"}'}, cast(Any, link))
        assert session.sonic.opus is False and session.talk.waiting == 0
        await asyncio.sleep(0.01)  # the pages are told beside the conversation
        assert "could not be given" in str(socket.got)

    asyncio.run(run())


def test_a_voice_cut_in_on_between_two_frames_sends_no_more(opened):
    async def run():
        session, socket = await begun()

        def cut_in():  # as the first frame goes out
            socket.on_bytes = None
            session.playback.cut += 1

        socket.on_bytes = cut_in
        await session.playback.play(bytes(FRAME * 3))
        assert [len(data) for data in socket.got if isinstance(data, bytes)] == [FRAME]

    asyncio.run(run())


def test_what_the_model_writes_of_an_utterance_is_its_speakers_whoever_has_the_microphone_by_then(opened):
    async def run():
        session, _ = await begun()
        link = cast(Any, session.sonic.current)
        a = session.members[0]
        b = Participant(cast(Any, Socket()), "B")
        session.members.append(b)
        session.people.update({a.id: a, b.id: b})
        session.room.many = True
        session.give(a)
        await session.sonic.speech_began(link, {})
        session.sonic.recent.append(bytes(960))  # what A said, as a new stream would be played it
        await session.sonic.speech_ended(link, {})
        await session.leave(a)  # gone before the model has written what it heard
        session.give(b)
        assert not session.sonic.recent  # nor is A's voice the beginning of what B says
        link.role = "USER"
        await session.sonic.written(link, {"content": "では失礼します"})
        assert [(turn["name"], turn["text"]) for turn in session.turns] == [("A", "では失礼します")]
        await session.sonic.speech_began(link, {})  # and from B's first words on, the stream's utterance is B's
        await session.sonic.written(link, {"content": "続けましょう"})
        assert [(turn["name"], turn["text"]) for turn in session.turns] == [("A", "では失礼します"), ("B", "続けましょう")]


async def called(session: Session, announced: bool) -> Participant:
    """A meeting in which A has been answered and the model has stepped back; then B names it, on the same stream."""
    link = cast(Any, session.sonic.current)
    a = session.members[0]
    b = Participant(cast(Any, Socket()), "B")
    session.members.append(b)
    session.people.update({a.id: a, b.id: b})
    session.room.many = True
    session.give(a)
    await session.sonic.speech_began(link, {})
    link.role = "USER"
    await session.sonic.written(link, {"content": "ずんだもん、明日の天気は"})
    await session.sonic.speech_ended(link, {})
    link.ended -= 5  # a while ago
    session.meeting.gate.open = False
    session.meeting.shut()
    link.told = session.to_tell()  # as a spare, opened in the pause, has been
    b.tape.extend((1.0 + index / 50, bytes(960)) for index in range(5))
    send = link.send

    async def played(*events):
        await send(*events)
        if announced and len([event for event in link.sent if "audioInput" in event]) == 2:
            await session.sonic.speech_began(link, {})  # while the tape is being played: the floor is not yet B's

    link.send = played
    await session.meeting.call(b, 1.0, 1.1)
    assert session.sonic.current is link and session.floor.now is b
    await session.sonic.written(link, {"content": "ずんだもん、会議室は空いてる"})
    return b


def test_an_utterance_that_called_is_the_callers_though_it_began_before_the_floor_was_theirs(opened):
    async def run():
        session, _ = await begun("--sonic-transcribe", "--sonic-gate", "ずんだもん")
        await called(session, announced=True)
        assert [(turn["name"], turn["text"]) for turn in session.turns] == [("A", "ずんだもん、明日の天気は"), ("B", "ずんだもん、会議室は空いてる")]

    asyncio.run(run())


def test_an_utterance_whose_beginning_went_unannounced_is_whoevers_microphone_was_being_played(opened):
    async def run():
        session, _ = await begun("--sonic-transcribe", "--sonic-gate", "ずんだもん")
        await called(session, announced=False)
        assert [(turn["name"], turn["text"]) for turn in session.turns] == [("A", "ずんだもん、明日の天気は"), ("B", "ずんだもん、会議室は空いてる")]

    asyncio.run(run())


class Ears:
    """Stands in for Amazon Transcribe listening to one page."""

    def __init__(self, *_, **__):
        self.on_result = None

    def feed(self, pcm) -> None:
        self.paused = False

    def pause(self) -> None:
        self.paused = True

    async def close(self) -> None: ...


MEETING = ("--sonic-transcribe", "--sonic-gate", "ずんだもん", "--sonic-gate-start", "on")


def test_whoever_comes_in_is_told_whether_the_room_is_a_meeting(opened, monkeypatch):
    async def run():
        monkeypatch.setattr(session_module, "TranscribeSession", Ears)
        session, first = await begun(*MEETING)
        assert session.room.gate is True
        late = Socket()
        await session.admit(Participant(cast(Any, late), "B"))
        await asyncio.sleep(0.01)  # until the pages have been written what they were told
        started = next(m for m in late.got if isinstance(m, dict) and m.get("type") == "session.started")
        assert started["gate"] is True  # the room's, whatever B's own page had chosen
        await session.meeting.switch(False)  # one page switches it: it is switched for all
        assert session.room.gate is False
        await asyncio.sleep(0.01)
        for socket in (first, late):
            assert {"type": "room.gate", "on": False} in socket.got
        await settled(session)

    asyncio.run(run())


def test_a_room_is_made_a_meeting_the_first_time_a_second_page_comes_in_and_not_again(opened, monkeypatch):
    async def run():
        monkeypatch.setattr(session_module, "TranscribeSession", Ears)
        session, first = await begun("--sonic-transcribe", "--sonic-gate", "ずんだもん", "--sonic-gate-start", "off")
        assert session.room.gate is False
        second = Socket()
        await session.admit(Participant(cast(Any, second), "B"))
        await asyncio.gather(*session.working)
        await asyncio.sleep(0.01)  # until the pages have been written what they were told
        assert session.room.gate is True
        for socket in (first, second):
            assert {"type": "room.gate", "on": True} in socket.got
        await session.meeting.switch(False)  # somebody switches it back: it stays as they left it, whoever comes in
        await asyncio.sleep(0.01)
        before = len(second.got)
        await session.admit(Participant(cast(Any, Socket()), "C"))
        await asyncio.gather(*session.working)
        assert session.room.gate is False
        await asyncio.sleep(0.01)
        told = [m["text"] for m in second.got[before:] if isinstance(m, dict) and m.get("type") == "activity"]
        assert told == [
            "C came in (the voice and the persona stay as whoever began the room set them)"
        ]  # and not that the model is there, as the first page is told
        await settled(session)

    asyncio.run(run())


def test_a_second_input_is_somebody_the_model_can_be_named_by_and_goes_with_the_last_page(opened, monkeypatch):
    async def run():
        monkeypatch.setattr(session_module, "TranscribeSession", Ears)
        session, first = await begun("--sonic-transcribe", "--sonic-gate", "ずんだもん", "--sonic-gate-start", "off")
        page, line = session.members[0], Socket()
        extra = Participant(cast(Any, line), "追加の入力")
        extra.extra = True
        await session.admit(extra)
        await asyncio.gather(*session.working)
        await asyncio.sleep(0.01)
        assert session.room.gate is True and extra.ears is not None  # two to be told apart, as with any other who comes in
        assert [m["type"] for m in line.got] == ["session.started"] and line.got[0]["id"] == extra.id
        assert [m for m in first.got if m.get("type") == "room.members"][-1]["members"] == ["A", "追加の入力"]
        session.meeting.heard(extra, 0.0, 1.0, "ずんだもん、聞こえる")
        await asyncio.gather(*session.working)
        assert session.floor.now is extra
        await session.leave(page)
        await extra.written(1)
        assert line.closed and not session.members and session.floor.now is None  # it keeps no conversation going by itself
        await session.leave(extra)  # (its socket's end, told after)
        late = Socket()
        other = Participant(cast(Any, late), "追加の入力")
        other.extra = True
        await session.admit(other)  # asked for while the page was still there
        await other.written(1)
        assert late.closed and not session.members
        await settled(session)

    asyncio.run(run())


def test_the_last_page_ends_the_conversation_though_a_second_input_is_still_in_it(opened):
    async def run():
        session, _ = await begun()
        page, extra = session.members[0], Participant(cast(Any, Socket()), "追加の入力")
        extra.extra = True
        session.members.append(extra)
        mute = SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data='{"type": "session.mute", "on": true}')
        session.room.inbox.put_nowait((extra, mute))  # it is muted apart from the microphone
        writes = SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data='{"type": "chat.text", "text": "こんにちは"}')
        session.room.inbox.put_nowait((extra, writes))  # but is no person's page, to write
        bye = SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data='{"type": "session.close"}')
        session.room.inbox.put_nowait((extra, bye))  # the second input being over ends nothing
        session.room.inbox.put_nowait((page, bye))
        await asyncio.wait_for(session.up(), 1)
        assert extra.leaving and extra.muted and not page.leaving and not page.muted and not session.working
        await settled(session)

    asyncio.run(run())


def test_a_room_that_cannot_be_a_meeting_stays_as_it_is_when_a_second_page_comes_in(opened):
    async def run():
        session, _ = await begun()  # no names to be called by
        await session.admit(Participant(cast(Any, Socket()), "B"))
        assert session.room.gate is None and not session.working
        await settled(session)

    asyncio.run(run())


def test_a_room_that_cannot_be_a_meeting_says_so_to_the_page_that_asked(opened):
    async def run():
        session, socket = await begun()  # no names to be called by
        assert session.room.gate is None
        await session.meeting.switch(True)
        await asyncio.sleep(0.01)
        assert {"type": "room.gate", "on": False} in socket.got and session.sonic.current is opened[0]


MIC = bytes(960)  # 20 ms of a microphone, quiet


def test_a_microphone_frame_to_a_stream_just_ended_ends_the_stream_and_not_the_room(opened):
    async def run():
        session, _ = await begun()
        dead = cast(Link, session.sonic.current)
        dead.fail, told = True, len(dead.sent)  # it takes no more, and its own end has not been heard yet
        for _ in range(3):
            await session.hear(session.members[0], MIC)  # raises nothing
        reason = session.sonic.ended[0].result()
        assert isinstance(reason, RuntimeError) and dead.gone and len(dead.sent) == told
        # Another is begun, as when a stream ends by itself; frames meanwhile, and the old one's end heard late, say nothing more.
        session.sonic.ended[0] = asyncio.get_running_loop().create_future()
        await session.hear(session.members[0], MIC)
        await dead.close()
        await asyncio.sleep(0)
        assert not session.sonic.ended[0].done()
        assert await session.sonic.switch()
        await session.hear(session.members[0], MIC)
        now = cast(Link, session.sonic.current)
        assert now is opened[-1] and "audioInput" in now.sent[-1] and not session.sonic.ended[0].done()
        await settled(session)

    asyncio.run(run())


def test_ones_voice_is_passed_on_from_just_before_it_is_loud_until_it_has_been_quiet_a_while(opened):
    async def run():
        room, (to_a, to_b) = Room("r"), (Socket(), Socket())
        a, b = (Participant(cast(Any, socket), name) for socket, name in ((to_a, "A"), (to_b, "B")))
        b.voices = True
        for one in (a, b):
            room.number(one)
            room.members.append(one)
        session = made(room)

        async def written() -> None:
            async with asyncio.timeout(2):
                while b.outbox or b.waiting:
                    await asyncio.sleep(0)

        quiet = [bytes([n]) * 960 for n in range(1, 60)]  # each its own, to be told apart: 20 ms
        for frame in [*quiet[:10], b"loud" * 240, *quiet[10:50]]:  # 0.2 s of quiet, a sound, 0.8 s of quiet
            session.pass_on(a, frame, loud=frame.startswith(b"loud"))
            await asyncio.sleep(0)  # as they come, B's page is written them
        await written()
        said = [bytes(data[2:]) for data in to_b.got]
        # The four frames before it, the loud one, and 0.6 s after (30 frames); all A's.
        assert said == [*quiet[6:10], b"loud" * 240, *quiet[10:40]] and {data[0] for data in to_b.got} == {a.number}
        assert to_a.got == []
        # Loud again just after it stopped being passed on: only what was not, before it (the last 0.2 s of quiet).
        to_b.got.clear()
        session.pass_on(a, b"LOUD" * 240, loud=True)
        await written()
        assert [bytes(data[2:]) for data in to_b.got] == [*quiet[46:50], b"LOUD" * 240]
        to_b.got.clear()
        session.pass_on(a, quiet[50], loud=False)
        for frame in quiet[51:53]:  # (30 frames of quiet, to where it stops; and one more)
            for _ in range(15):
                session.pass_on(a, frame, loud=False)
                await asyncio.sleep(0)
        await written()
        to_b.got.clear()
        session.pass_on(a, b"LOUD" * 240, loud=True)
        await written()
        assert [bytes(data[2:]) for data in to_b.got] == [quiet[52], b"LOUD" * 240]  # the one frame that was not

    asyncio.run(run())


def test_a_frame_that_is_no_samples_is_neither_heard_nor_passed_on(opened):
    async def run():
        session, _ = await begun()
        a = session.room.members[0]
        session.members.append(a)
        for data in (b"", bytes(959)):
            await session.hear(a, data)
        assert not a.before and not a.lately and a.still == float("inf")

    asyncio.run(run())


def test_one_who_comes_into_a_full_room_is_told_so_and_is_heard_once_somebody_goes(opened):
    async def run():
        session = made(Room("r"))
        sockets = [Socket() for _ in range(257)]
        pages = [Participant(cast(Any, socket), f"P{n}") for n, socket in enumerate(sockets)]
        for page in pages:
            await session.admit(page)
        assert [page.number for page in pages[:255]] == list(range(1, 256)) and pages[255].number == pages[256].number == 0
        await session.leave(pages[9])
        assert (pages[255].number, pages[256].number) == (10, 0)  # in the order they came
        # Who the number is now is waiting to be written already: before any frame marked with it can be passed on.
        roster = json.loads(cast(str, pages[0].outbox[-1]))
        assert roster["type"] == "room.members" and (pages[255].id, 10) in zip(roster["ids"], roster["voices"], strict=True)
        session.mute(pages[0], True)  # each is written as it happens: the last a page gets is how it is now
        await session.leave(pages[20])
        await asyncio.sleep(0.01)
        last = [event for event in sockets[0].got if isinstance(event, dict) and event.get("type") == "room.members"][-1]
        assert pages[20].id not in last["ids"] and last["muted"] == ["P0"] and (pages[256].id, 21) in zip(last["ids"], last["voices"], strict=True)
        for page in pages[255:]:
            async with asyncio.timeout(2):
                while page.outbox or page.waiting:
                    await asyncio.sleep(0)
        told = [[event["text"] for event in socket.got if event.get("type") == "activity" and "your voice" in event["text"]] for socket in sockets[255:]]
        assert [len(texts) for texts in told] == [2, 2] and all("hear your voice now" in texts[1] for texts in told)

    asyncio.run(run())


def test_a_muted_microphone_lets_go_of_the_model_is_waited_for_by_nothing_and_is_told_to_everyone(opened, monkeypatch):
    async def run():
        monkeypatch.setattr(session_module, "TranscribeSession", Ears)
        session, _ = await begun("--sonic-transcribe")
        a, to_b = session.room.members[0], Socket()
        b = Participant(cast(Any, to_b), "B")
        a.ears = cast(Any, Ears())
        session.room.number(a)  # (as it would have been given, had it come in by the door)
        b.voices = True
        await session.admit(b)
        loud = b"\x00\x20" * 480
        await session.hear(a, loud)
        assert session.floor.now is a and session.pacer() is a
        session.mute(a, True)
        assert session.floor.now is None and session.pacer() is b and cast(Any, a.ears).paused
        sent = len(opened[-1].sent)
        await session.hear(a, loud)  # sent before its page knew: neither heard nor passed on
        await asyncio.sleep(0.01)
        assert session.floor.now is None and len(opened[-1].sent) == sent
        assert sum(isinstance(m, bytes) for m in to_b.got) == 1  # A's one frame before it was muted, and no more
        await session.hear(b, bytes(960))  # B's microphone keeps the stream going now
        assert len(opened[-1].sent) == sent + 1
        session.mute(b, True)  # nobody's microphone comes: the stream is kept going from here
        ticking = asyncio.ensure_future(session.tick())
        await asyncio.sleep(0.2)
        ticking.cancel()
        assert 5 <= len(opened[-1].sent) - sent - 1 <= 12
        await asyncio.sleep(0.01)
        rosters = [m for m in to_b.got if isinstance(m, dict) and m.get("type") == "room.members"]
        assert rosters[-1]["muted"] == ["A", "B"]
        # Who each one is, and what their frames are marked with; and each page is told which of them it is.
        assert rosters[-1]["ids"] == [a.id, b.id] and rosters[-1]["voices"] == [a.number, b.number] and a.number != b.number
        assert [m["id"] for m in to_b.got if isinstance(m, dict) and m.get("type") == "session.started"] == [b.id]
        session.mute(a, False)
        await session.hear(a, loud)
        assert session.floor.now is a and session.pacer() is a
        await settled(session)

    asyncio.run(run())


def test_a_packed_microphone_is_unpacked_to_be_heard_and_passed_on_packed_to_those_who_take_it_so(opened):
    async def run():
        session, _ = await begun()
        a, (to_b, to_c) = session.room.members[0], (Socket(), Socket())
        b, c = Participant(cast(Any, to_b), "B"), Participant(cast(Any, to_c), "C")
        a.packs = b.voices = b.opus = c.voices = True  # A's page sends packets; B takes them, C takes samples
        session.room.number(a)
        for one in (b, c):
            await session.admit(one)
        packer = Packer()
        tone = (9000 * np.sin(2 * np.pi * 440 * np.arange(50 * 480) / 24000)).astype("<i2").tobytes()
        frames = [bytes(960)] * 10 + [tone[at : at + 960] for at in range(0, len(tone), 960)] + [bytes(960)] * 40
        packets = [packet for frame in frames for packet in packer.pack(frame)]
        sent = len(opened[-1].sent)
        for packet in packets:
            await session.unpack(a, packet)
            await asyncio.sleep(0)
        async with asyncio.timeout(2):
            while any(one.outbox or one.waiting for one in (b, c)):
                await asyncio.sleep(0)
        assert len(opened[-1].sent) - sent >= 50  # the model heard it: A has the microphone from when it was loud
        got_b = [m for m in to_b.got if isinstance(m, bytes)]
        got_c = [m for m in to_c.got if isinstance(m, bytes)]
        # From just before the tone to 0.6 s after it, the same frames to both: to B as A's page packed them, to C as samples.
        assert 80 <= len(got_b) <= 90 and len(got_c) == len(got_b)
        assert {m[:2] for m in got_b} == {b"\x01\x01"} and {m[:2] for m in got_c} == {b"\x01\0"}
        assert all(m[2:] in packets for m in got_b) and all(len(m) == 2 + 960 for m in got_c)
        loudest = max(int(np.abs(np.frombuffer(m[2:], dtype="<i2")).max()) for m in got_c)
        assert 8000 < loudest < 10000  # what was said, as it was said
        before = len(got_b)
        await session.unpack(a, b"\xff" * 2000)  # no packet: nothing is made of it
        session.unpacked(a)  # A's encoder failed: samples from here on, to everyone who hears it
        await session.hear(a, tone[:960])
        await asyncio.sleep(0.01)
        assert len([m for m in to_b.got if isinstance(m, bytes)]) > before and to_b.got[-1][:2] == b"\x01\0"
        await settled(session)

    asyncio.run(run())


def test_a_voice_that_moves_the_creature_with_haiku_has_what_it_names_and_is_told_what_has_happened(opened, monkeypatch):
    async def go():
        answers: list[asyncio.Future] = []

        async def direct(turns, definition):
            answers.append(asyncio.get_running_loop().create_future())
            return await answers[-1]

        async def answered(event):
            """Haiku answers what it is being asked, and that is done with."""
            async with asyncio.timeout(2):
                while not answers or answers[-1].done():  # until Haiku has been asked
                    await asyncio.sleep(0)
                asked = answers[-1]
                asked.set_result(character.event(room().definition, event))
                while director.busy and answers[-1] is asked:
                    await asyncio.sleep(0)

        async def looked() -> list[str]:
            await session.sonic.tool_used(cast(Any, link), {"toolName": "look_around", "toolUseId": "t", "content": "{}"})
            return [line.split(": ", 1)[1] for line in results(link)[-1]["situation"].split("\n")]

        async def named(given: dict) -> list[str]:
            """The voice moves the creature itself, and is told what has happened."""
            await session.sonic.tool_used(cast(Any, link), {"toolName": "do_action", "toolUseId": "t", "content": json.dumps(given)})
            return [line.split(": ", 1)[1] for line in results(link)[-1]["situation"].split("\n")]

        def doing() -> str:
            return cast(character.Did, body.last()).args["what"]

        def face() -> str:
            return next(did.args["as"] for did in reversed(body.done()) if did.op == "expression")

        monkeypatch.setattr(character, "direct", direct)
        session, _ = await begun()
        link, body, director = opened[0], session.avatar, cast(Any, session.director)
        offered = next(event["promptStart"] for event in link.sent if "promptStart" in event)["toolConfiguration"]["tools"]
        assert {"do_action", "look_around"} <= {tool["toolSpec"]["name"] for tool in offered}
        one = session.room.members[0]

        # Reading on the sofa, and spoken to: it looks around, and is told how things are.
        await session.heard("いまどこにいる？", one)
        assert await looked() == [
            "to begin with, the creature went to the sofa to read a book",
            "the creature went to the sofa to read a book",
        ]  # spoken to, it reads on

        # It says it will make tea: Haiku is asked, and what it answers is done, and kept with what was said.
        await session.saying("お茶を淹れてくるのだ")
        await answered({"do": "tea"})
        assert doing() == "tea" and session.talk.events()[id(session.turns[-1])] == ["the creature went to the kitchen to make tea"]
        assert await looked() == [
            "the creature went to the kitchen to make tea",
            "the creature went to the kitchen to make tea",
        ]  # what happened, and how things are
        await session.heard("外はどう？", one)
        await session.saying("見てみるのだ")
        await answered({"do": "look", "expression": "happy"})
        assert doing() == "look" and face() == "happy"
        assert session.talk.events()[id(session.turns[-1])] == ["the creature went to the window to look out"]

        # A new stream is told what happened, with the words of the user's that it came after; and so is who reads the transcript.
        await session.sonic.connect(session.history_of(session.turns), "")
        past = [event["textInput"]["content"] for event in opened[-1].sent if "textInput" in event and event["textInput"]["contentName"].startswith("past-")]
        assert past[0] == (  # (the first turn there was: with what the creature was at before anything was said)
            "<system-reminder>What happened in the room before this: to begin with, the creature went to the sofa to read a book.</system-reminder>\n"
            "いまどこにいる？\n"
            "<system-reminder>What happened in the room after this: the creature went to the kitchen to make tea.</system-reminder>"
        )
        assert (await session.script())[0]["text"] == "いまどこにいる？\nevent (before this): to begin with, the creature went to the sofa to read a book"
        # And that whoever writes the page was asked, with the words of the user's it was asked for.
        assert not any("ask_builder" in said for said in past)
        last = session.sonic.log.last_user()
        assert last and last["text"] == "外はどう？"
        last["built"] = True  # (as tool_used leaves it: test_pages)
        await session.sonic.connect(session.history_of(session.turns), "")
        past = [event["textInput"]["content"] for event in opened[-1].sent if "textInput" in event and event["textInput"]["contentName"].startswith("past-")]
        assert [said.split("\n")[0] for said in past if "<system-reminder>ask_builder was called for this.</system-reminder>" in said] == ["外はどう？"]
        told = session.history_of(session.turns)
        session.talk.history.append(
            character.Did(time.monotonic(), "do", {"what": "doze"}, "whim")
        )  # what happens after a stream has been told is not something it was told
        assert len(session.talk.events()[id(session.turns[-1])]) == 2 and all("doze" not in "".join(turn.get("events", [])) for turn in told)
        session.talk.history.pop()
        assert past[1] == "お茶を淹れてくるのだ"  # the note is not in the voice's own words, where it would be its to say again
        assert "event: the creature went to the window to look out" in (await session.script())[-1]["text"]

        # What it takes up by itself is kept in the same history, and read with the rest: by who reads the
        # transcript, and by the stream put in this one's place, which is told the conversation so far as it begins.
        # So that one, when it looks, is told only what has happened since.
        assert len(await looked()) == 2 and len(await looked()) == 1
        session.talk.history.append(character.Did(time.monotonic(), "do", {"what": "write"}, "whim"))
        assert (await session.script())[-1]["text"].endswith("event: the creature went to the desk to write, of its own accord")
        switching = asyncio.ensure_future(session.sonic.switch())
        await asyncio.sleep(0)  # the stream is being opened, told the conversation as it was read just now
        session.talk.history.append(character.Did(time.monotonic(), "do", {"what": "doze"}, "whim"))  # which this is not in
        assert await switching
        link = cast(Link, session.sonic.current)
        carried = "".join(event["textInput"]["content"] for event in link.sent if "textInput" in event)
        assert "the creature went to the desk to write, of its own accord" in carried and "doze" not in carried
        assert (await looked())[:-1] == ["the creature went to the sofa to doze, of its own accord"]  # (and how things are now)

        # It goes to make tea itself, through its tool: it is told what has happened with that; and of what Haiku
        # answers about the words of that turn, even a turn late, only the face is done.
        await session.heard("のど渇かない？", one)
        await session.saying("のどが渇いたのだ")
        assert (await named({"do": "tea"}))[-2:] == ["the creature went to the kitchen to make tea", "the creature went to the kitchen to make tea"]
        session.note("user", "（ほかの人どうしの話）", one)  # heard by the ears alone: no turn of the model's
        await session.saying("お茶を淹れてくるのだ")
        await answered({"do": "doze", "expression": "sleepy"})
        await answered({"do": "doze"})  # and what it was asked meanwhile, of the same turn
        assert doing() == "tea" and face() == "sleepy"
        # A face of its own, and nothing to do: what to do is Haiku's to say, and the face is not.
        await session.heard("えっ、雪だよ", one)
        await named({"expression": "surprised"})
        await session.saying("ほんとなのだ")
        await answered({"do": "look", "expression": "happy"})
        assert doing() == "look" and face() == "surprised"
        # What Haiku answers of an earlier turn's words does not undo what the voice has named since.
        await session.heard("なにか飲む？", one)
        await session.saying("うーん")  # (Haiku is asked of this)
        await session.heard("眠そうだね", one)
        await named({"do": "doze"})
        await answered({"do": "tea"})
        assert doing() == "doze"

    asyncio.run(go())


def test_a_stream_put_in_anothers_place_before_anything_is_said_is_told_nothing_and_so_all_of_it_when_it_looks(opened):
    async def run():
        session, _ = await begun()
        session.talk.history.append(character.Did(time.monotonic(), "do", {"what": "tea"}, "whim"))
        assert await session.sonic.switch()
        link = opened[-1]
        assert link.told == [] and not session.talk.told
        await session.sonic.tool_used(cast(Any, link), {"toolName": "look_around", "toolUseId": "t", "content": "{}"})
        lines = [line.split(": ", 1)[1] for line in results(link)[-1]["situation"].split("\n")]
        assert lines[:2] == ["to begin with, the creature went to the sofa to read a book", "the creature went to the kitchen to make tea, of its own accord"]

    asyncio.run(run())


def test_the_voice_is_told_all_that_has_happened_to_the_creature_since_it_was_last_told_however_much_and_however_long_ago():
    from duplex_voice.talk import Talk

    async def send(state):
        pass

    talk, now = Talk(send, shelf()), time.monotonic()
    acts = ["read", "tea", "look", "write", "browse", "doze"] * 2
    talk.body.history[1:] = [character.Did(now - 600 + 50 * n, "do", {"what": act}, "begin" if n == 0 else "whim") for n, act in enumerate(acts)]
    lines = talk.seen()["situation"].split("\n")
    assert (
        len(lines) == len(acts) + 1
        and lines[0] == "10 min ago: to begin with, the creature went to the sofa to read a book"
        and lines[-1].startswith("latest: ")
    )
    assert talk.seen()["situation"].split("\n") == [lines[-1]]  # and then only what is new


def do(what: str, **more: Any) -> dict:
    """An event that has the room's creature do something (and whatever else is named)."""
    return {"do": {"what": what}, **more}


def test_what_is_done_is_written_down_in_the_pages_own_words_and_sent_to_the_pages():
    async def go():
        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        noted: list[tuple[str, str]] = []
        body = character.Body(send, [], lambda line, why: noted.append((line, why)), page=room())

        def doing() -> tuple[str, str]:
            did = cast(character.Did, body.last())
            return did.args["what"], did.why

        assert body.now() == "the creature went to the sofa to read a book"
        body.heard()
        body.said("本を読んでいるのだ")  # spoken to and speaking, it reads on
        assert doing() == ("read", "begin") and not sent
        await body.asking(True)
        assert doing() == ("research", "asked") and body.thinking
        assert [m["event"] for m in sent] == [
            {"at": sent[0]["event"]["at"], "kind": "app", "name": "asking", "on": True},
            {"at": sent[1]["event"]["at"], "kind": "op", "name": "do", "args": {"what": "research"}, "why": "asked"},
        ]
        assert all(m["type"] == "stage.event" and m["now"] >= m["event"]["at"] >= 0 for m in sent)
        await body.asking(False)
        await body.move(do("tea"))
        happened = len(body.history)
        await body.move(do("tea"))  # what it is doing already: nothing has happened
        assert len(body.history) == happened
        await body.move(do("face", expression={"as": "happy"}))
        await body.move({})
        await body.move({"do": {"what": "fly"}, "sing": {}})  # not what the page has: nothing
        assert doing() == ("face", "said") and sent[-1]["event"]["name"] == "expression"
        await body.move({"expression": {"as": "happy"}})  # a face lasts a moment: made again, it is made again
        assert [m["event"]["name"] for m in sent[-2:]] == ["expression", "expression"]
        await body.move(do("write"))
        body.history.append(character.Did(time.monotonic(), "do", {"what": "write"}, "whim", 5.0))  # writing, as its own life might have it
        await body.move(do("write"))  # and it says that it will: no longer a whim, to be left for another
        assert doing() == ("write", "said")
        assert noted == [
            ("the creature went to the desk to look something up, while the expert is asked", "asked"),
            ("the creature went to the kitchen to make tea", "said"),
            ("the creature went to right in front of the user", "said"),
            ("the creature went to the desk to write", "said"),
            ("the creature went to the desk to write", "said"),
        ]
        # What was done, as anyone is told it later: the same words, from the same record (a face is not in it).
        assert [line for _, line in body.taken()] == [
            "to begin with, the creature went to the sofa to read a book",
            *(line for line, _ in noted[:-1]),
            "the creature went to the desk to write, of its own accord",
            noted[-1][0],
        ]
        # A page that comes in is sent all of it, with the page there is.
        state = body.state()
        assert state["type"] == "stage.events" and state["page"] == {"url": room().url, "name": "小さな部屋"}
        assert [event["name"] for event in state["events"]][:4] == ["do", "asking", "do", "asking"] and state["events"][0]["why"] == "begin"
        assert len(state["events"]) == len([event for event in body.history if isinstance(event, character.Did | character.Asked)])

    asyncio.run(go())


def test_the_creature_lives_its_own_life_through_the_talk_and_leaves_what_it_went_to_do_once_it_has_been_quiet(monkeypatch):
    async def go():
        async def send(state):
            pass

        async def lived():
            for _ in range(3):  # a few rounds of its life
                await pause(0)

        clock, pause = [1000.0], asyncio.sleep
        monkeypatch.setattr(character.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(character.asyncio, "sleep", lambda seconds: pause(0))
        monkeypatch.setattr(character.random, "choice", lambda among: among[0])
        monkeypatch.setattr(character.random, "random", lambda: 0.0)  # (a whim lasts the least it may)
        body = character.Body(send, [], page=room())
        least = body.definition.idle[0].stay[0]

        def doing() -> tuple[str, str]:
            did = cast(character.Did, body.last())
            return did.args["what"], did.why

        life = asyncio.ensure_future(body.live())
        try:
            await lived()
            assert doing() == ("read", "begin")  # as things are to begin with, for a moment
            body.heard()
            clock[0] += 5
            await lived()
            assert doing() == ("tea", "whim")  # spoken to a moment ago, and off to something of its own
            await body.move(do("look"))
            body.said("あ" * 200)  # 26 seconds of it
            clock[0] += 20
            await lived()
            assert doing() == ("look", "said")  # long since it began, and it is still speaking
            clock[0] += 6 + character.QUIET - 1
            await lived()
            assert doing() == ("look", "said")  # not yet quiet for long enough
            clock[0] += 2
            await lived()
            assert doing() == ("tea", "whim")  # left for something of its own
            await body.move(do("tea"))  # what it is at already, it now says it will do
            assert doing() == ("tea", "said")
            clock[0] += character.QUIET + 60
            await lived()
            assert doing() == ("browse", "whim")  # and what it leaves is not what it takes up next
            # A whim lasts as long as the page says: not left before that.
            clock[0] += least - 1
            await lived()
            assert doing() == ("browse", "whim")
            clock[0] += 2
            await lived()
            assert doing() == ("tea", "whim")
            # Taking something up by itself is no talk: the quiet is counted from the words, as before.
            assert body.talked() < clock[0] - 60
            # With the expert it stays at what the page has for that however long the answer takes, and for a quiet while after it.
            await body.asking(True)
            clock[0] += 300
            await lived()
            assert doing() == ("research", "asked")
            await body.asking(False)
            clock[0] += character.QUIET - 1
            await lived()
            assert doing() == ("research", "asked")
            clock[0] += 2
            await lived()
            assert doing() == ("tea", "whim")
        finally:
            life.cancel()
            await asyncio.gather(life, return_exceptions=True)

    asyncio.run(go())


def test_a_page_with_nothing_to_do_while_idle_is_left_as_it_is_and_what_the_record_does_not_tell_of_still_lasts_its_time(monkeypatch):
    async def go():
        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        async def lived(life):
            for _ in range(5):
                await pause(0)
            assert not life.done()  # (it has not fallen over)

        clock, pause = [1000.0], asyncio.sleep
        monkeypatch.setattr(character.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(character.asyncio, "sleep", lambda seconds: pause(0))
        monkeypatch.setattr(character.random, "random", lambda: 0.0)
        wave = {"wave": {"say": "手を振る", "args": {}, "told": "it waved"}}
        bare = pages.Page("pages/bare/index.html", pages.definition({"name": "n", "describe": "d", "ops": wave}))
        body = character.Body(send, [], page=bare)
        life = asyncio.ensure_future(body.live())
        clock[0] += 600  # long past when a whim would be due
        await lived(life)
        assert not sent and body.now() == "nothing has been done yet" and body.history == [character.Shown(1000.0, bare)]
        await body.asking(True)  # nothing is done for that either: the pages are told all the same
        assert [m["event"]["name"] for m in sent] == ["asking"]
        await body.asking(False)
        await body.move(character.event(bare.definition, {"wave": True}) or {})
        assert body.now() == "it waved" and sent[-1]["event"] == {"at": sent[-1]["event"]["at"], "kind": "op", "name": "wave", "args": {}, "why": "said"}
        life.cancel()
        await asyncio.gather(life, return_exceptions=True)

        # Something to do while idle that the record does not tell of (a blink): done once, and again when its time is up.
        blink = {"blink": {"say": "まばたき", "args": {}}}
        idle = pages.Page("pages/idle/index.html", pages.definition({"name": "n", "describe": "d", "ops": blink, "idle": [{"op": "blink", "stay": [10, 16]}]}))
        sent.clear()
        body = character.Body(send, [], page=idle)
        life = asyncio.ensure_future(body.live())
        clock[0] += 3
        await lived(life)
        assert len(sent) == 1 and body.now() == "nothing has been done yet"
        clock[0] += 9
        await lived(life)
        assert len(sent) == 1
        clock[0] += 2
        await lived(life)
        assert len(sent) == 2
        life.cancel()
        await asyncio.gather(life, return_exceptions=True)

    asyncio.run(go())


def test_what_is_chosen_while_idle_is_not_how_things_are_already_operation_by_operation(monkeypatch):
    async def go():
        async def send(message):
            pass

        clock, pause = [1000.0], asyncio.sleep
        monkeypatch.setattr(character.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(character.asyncio, "sleep", lambda seconds: pause(0))
        monkeypatch.setattr(character.random, "choice", lambda among: among[0])
        ops = {name: {"say": "s", "args": {"to": {"enum": ["a", "b"]}}, "told": name + " {to}"} for name in ("go", "light")}
        idle = [{"op": "go", "args": {"to": "a"}}, {"op": "light", "args": {"to": "a"}}, {"op": "go", "args": {"to": "b"}}]
        body = character.Body(send, [], page=pages.Page("pages/two/index.html", pages.definition({"name": "n", "describe": "d", "ops": ops, "idle": idle})))
        life = asyncio.ensure_future(body.live())
        done: list[str] = []
        for _ in range(3):
            clock[0] += 60
            for _ in range(3):
                await pause(0)
            done.append(body.now())
        life.cancel()
        await asyncio.gather(life, return_exceptions=True)
        assert done == ["go a", "go a; light a", "light a; go b"]  # (the light being on, going where it is already is not chosen again)

    asyncio.run(go())


def test_a_definition_that_cannot_be_used_is_refused_in_words():
    good: dict[str, Any] = {
        "name": "n",
        "describe": "d",
        "ops": {"go": {"say": "行く", "args": {"to": {"enum": ["a", "b"], "words": {"a": "the a"}}}, "told": "went to {to}"}},
    }
    made = pages.definition({**good, "idle": [{"op": "go", "args": {"to": "a"}}], "on": {"asking": {"op": "go", "args": {"to": "b"}}}})
    assert made.ops["go"].line({"to": "a"}) == "went to the a" and made.ops["go"].line({"to": "b"}) == "went to b"
    assert made.given({"go": "a"}) == {"go": {"to": "a"}} and made.given({"go": "c"}) == {} and made.given('{"go": "b"}') == {"go": {"to": "b"}}

    def op(**changed: Any) -> dict:
        return {**good, "ops": {"go": {**good["ops"]["go"], **changed}}}

    number = {"level": {"type": "number", "minimum": 0, "maximum": 1}}
    several = pages.definition(op(args={**number, "on": {"type": "boolean"}}, told="set to {level}"))
    assert several.schema()["properties"]["go"]["additionalProperties"] is False
    assert several.given({"go": {"level": 0.5, "on": True}}) == {"go": {"level": 0.5, "on": True}}
    for wrong in (
        {"level": 2, "on": True},
        {"level": float("nan"), "on": True},
        {"level": True, "on": True},
        {"level": -(10**400), "on": True},
        {"level": 0.5},
        {"level": 0.5, "on": True, "x": 1},
        0.5,
    ):
        assert several.given({"go": wrong}) == {}
    none = pages.definition(op(args={}, told="went"))
    assert none.schema()["properties"]["go"]["enum"] == [True] and none.given({"go": True}) == {"go": {}} and none.given({"go": False}) == {}
    unfit: list[Any] = [
        [],
        {**good, "ops": {}},
        {**good, "ops": {"type": good["ops"]["go"]}},  # an event names its kind by that
        {**good, "ops": {"Go": good["ops"]["go"]}},
        {**good, "name": ""},
        {**good, "begin": {"op": []}},
        {**good, "begin": {"op": "go", "args": {"to": "c"}}},
        {**good, "idle": [{"op": "go", "args": {"to": "a"}, "stay": [5, 2]}]},
        {**good, "idle": [{"op": "go", "args": {"to": "a"}, "stay": [5, float("inf")]}]},
        {**good, "on": {"asking": {"op": "fly"}}},
        op(told="went to {where}"),
        op(told="went to {where-to}"),
        op(told="went to {to"),
        op(args={"to": {"enum": ["a", "a"]}}),
        op(args={"to": {"enum": ["a"], "words": {"z": "the z"}}}),
        op(args={"to": {"type": "number", "minimum": 0, "maximum": float("inf")}}, told=""),
        op(args={"to": {"type": "number", "minimum": 1, "maximum": 0}}, told=""),
        op(args={"to": {"type": "number", "minimum": 0, "maximum": 10**400}}, told=""),
        op(args={"to": {"type": "text"}}, told=""),
        op(say=""),
    ]
    for given in unfit:
        with pytest.raises(pages.Unfit):
            pages.definition(given)


def test_a_voice_is_told_to_find_out_how_its_creature_is_before_saying_what_it_does(opened):
    async def go():
        await begun()
        system = next(event["textInput"]["content"] for event in opened[0].sent if event.get("textInput", {}).get("contentName") == "system")
        assert character.LOOKS in system  # and it is told to: asked what it is doing, it would otherwise make it up

    asyncio.run(go())


def test_a_question_given_up_while_the_pages_are_being_told_is_no_longer_asked():
    from duplex_voice.talk import Talk

    async def go():
        held = asyncio.Event()

        async def send(state):
            if state.get("event", {}).get("why") == "asked" and not held.is_set():
                held.set()
                await asyncio.Event().wait()  # the page is not taking it

        talk = Talk(send, shelf())

        async def ask():
            async with talk.asking():
                raise AssertionError("not reached")

        asking = asyncio.ensure_future(ask())
        async with asyncio.timeout(2):
            await held.wait()
        assert talk.waiting == 1 and talk.body.thinking
        asking.cancel()
        await asyncio.gather(asking, return_exceptions=True)
        assert talk.waiting == 0 and not talk.body.thinking
        assert talk.heard("やあ")["id"] == 1 and talk.saying("うん") and talk.heard("ねえ")["id"] == 3
        for turn in talk.turns[:2]:
            talk.history.remove(turn)  # whatever is dropped of the history, a turn's number is its own
        talk.saying("なに")
        assert talk.heard("あのね")["id"] == 5

    asyncio.run(go())


def test_what_the_model_is_to_know_is_told_with_the_next_thing_it_asks_for(opened):
    async def run():
        session, _ = await begun()
        speaker: Speaker = session.sonic  # the model is what talks, in the shape the conversation asks for
        link = opened[0]
        await speaker.tell("窓が割れた")
        assert not any("textInput" in event for event in link.sent[-1:])  # written to it, it would answer aloud
        use = {"toolName": "look_around", "toolUseId": "t", "content": "{}"}
        await session.sonic.tool_used(cast(Any, link), use)
        assert results(link)[-1]["notices"] == "窓が割れた"
        await session.sonic.tool_used(cast(Any, link), use)
        assert "notices" not in results(link)[-1]  # once

    asyncio.run(run())


def test_what_the_model_is_to_know_is_kept_until_a_result_has_been_given_with_it(opened):
    async def run():
        session, _ = await begun()
        link = opened[0]
        use = {"toolName": "look_around", "toolUseId": "t", "content": "{}"}
        await session.sonic.tell("窓が割れた")
        link.fail = True
        with pytest.raises(RuntimeError):
            await session.sonic.tool_used(cast(Any, link), use)
        link.fail = False
        await session.sonic.tell("雨が降ってきた")
        await session.sonic.give(cast(Any, link), "u", {"answer": "42"})  # the expert's answer carries it as well
        assert results(link)[-1] == {"answer": "42", "notices": "窓が割れた\n雨が降ってきた"}
        assert session.sonic.notes == []

    asyncio.run(run())


def test_a_voice_cut_short_while_asides_are_talked_over_is_still_played_to_its_end(opened):
    class Faster:
        def flush(self) -> bytes:
            return b"\x01\x00" * 4

        def reset(self) -> None: ...

    async def run():
        session, _ = await begun()
        session.playback.faster, played = cast(Any, Faster()), []

        async def play(pcm: bytes, unit: object = None) -> None:
            played.append(pcm)

        session.playback.play = play  # type: ignore[method-assign]
        await session.sonic.content_ended(cast(Any, opened[0]), {"stopReason": "INTERRUPTED", "type": "AUDIO"})
        assert played == [b"\x01\x00" * 4]
        session.over, played[:] = False, []
        await session.sonic.content_ended(cast(Any, opened[0]), {"stopReason": "INTERRUPTED", "type": "AUDIO"})
        assert played == []  # dropped, with whatever else was waiting

    asyncio.run(run())


def test_a_result_being_given_does_not_share_what_the_model_is_to_know_with_another(opened):
    async def run():
        session, _ = await begun()
        link = opened[0]
        await session.sonic.tell("窓が割れた")
        await asyncio.gather(session.sonic.give(cast(Any, link), "a", {"n": 1}), session.sonic.give(cast(Any, link), "b", {"n": 2}))
        assert [result.get("notices") for result in results(link)[-2:]] == ["窓が割れた", None]

    asyncio.run(run())


def test_a_model_whose_stream_ends_is_given_another_once_and_then_cannot_go_on(opened):
    async def run():
        room, socket = Room("r"), Socket()
        room.members.append(Participant(cast(Any, socket), "A"))
        session = made(room)
        await session.sonic.open()
        failing = asyncio.ensure_future(session.sonic.failed())
        session.sonic.over_for(session.sonic.current, RuntimeError("broken"))
        async with asyncio.timeout(2):
            while len(opened) < 2 or session.sonic.current is not opened[1]:
                await asyncio.sleep(0)
            assert not failing.done()
            session.sonic.over_for(session.sonic.current, None)  # again, at once
            assert isinstance(await failing, RuntimeError)
        await session.sonic.close()
        await settled(session)
        assert [link.closed for link in opened] == [True, True] and all(task.done() for task in session.sonic.tasks)

    asyncio.run(run())


def test_the_pages_say_what_they_play_and_what_none_began_to_play_is_not_kept_as_said(opened):
    async def run():
        session, socket = await begun()
        reported: list[tuple] = []
        session.engine.played = lambda unit, done: reported.append((unit, done))  # type: ignore[method-assign]
        await session.saying("まえに", unit="z")  # before any page said what it plays
        await session.voice(bytes(960), "z")
        await session.voice_over("z")
        await session.saying("やあ", unit="a")
        await session.voice(bytes(960), "a")
        await session.voice_over("a")
        await session.saying("お茶にする", unit="b")
        await session.voice(bytes(960), "b")
        await session.saying("そのあとでね", unit="c")  # its voice has not come yet
        await asyncio.sleep(0.05)
        marks = [(event["id"], event.get("end", False)) for event in socket.got if isinstance(event, dict) and event.get("type") == "voice.unit"]
        assert marks == [(1, False), (1, True), (2, False), (2, True), (3, False)]  # where each begins, and those all given
        session.playback.played({"type": "played", "id": 2, "done": False})
        session.playback.played({"type": "played", "id": 2, "done": True})
        session.playback.played({"type": "played", "id": 2, "done": True})  # said twice, by a second page: once
        session.playback.played({"type": "played", "id": 9, "done": True})  # of nothing given
        assert reported == [("a", False), ("a", True)] and session.playing()  # more is on its way
        said = session.turns[-1]
        assert said["text"] == "まえに やあ お茶にする そのあとでね "
        await session.playback.hush()  # cut in on before any page began to play the rest
        # What was said before a page first reported stays (nothing is known of it either way), as does what was heard.
        assert said["text"] == "まえに やあ " and not session.playback.units and not session.playing()
        # A unit a page drops by itself (too far behind) is done with, and was not begun.
        await session.saying("それで", unit="d")
        await session.voice(bytes(960), "d")
        session.playback.played({"type": "played", "id": 4, "done": True})
        assert reported[-1] == ("d", True) and ("d", False) not in reported
        await session.playback.hush()
        assert said["text"] == "まえに やあ "
        # Dropped by one page, and played by another after all: begun, and so heard.
        await session.saying("ところで", unit="e")
        await session.voice(bytes(960), "e")
        session.playback.played({"type": "played", "id": 5, "done": True})
        session.playback.played({"type": "played", "id": 5, "done": False})
        assert reported[-2:] == [("e", True), ("e", False)] and not session.playback.units
        await session.playback.hush()
        assert said["text"] == "まえに やあ ところで "

    asyncio.run(run())


def test_what_the_creature_takes_up_by_itself_is_written_to_the_model_in_a_quiet_moment_and_not_often(opened, monkeypatch):
    from duplex_voice.nova import sonic

    async def run(*args: str) -> tuple[Any, Link]:
        session, _ = await begun(*args)
        return session, opened[-1]

    def notes(link: Link) -> list[str]:
        return [e["textInput"]["content"] for e in link.sent if "textInput" in e and e["textInput"]["contentName"].startswith("noticed-")]

    async def scenario():
        session, link = await run()

        def quiet_since(at: float) -> None:
            monkeypatch.setattr(session.talk.body, "talked", lambda: at)

        quiet = time.monotonic() - sonic.QUIET - 1
        quiet_since(quiet)
        # What it takes up when it is no moment to say so is not lost: it is told all of it at the next there is.
        began = time.monotonic()
        session.talk.body.history[1:] = [  # (all but which page is shown)
            character.Did(began - 100, "do", {"what": "read"}, "begin"),
            character.Did(began - 30, "do", {"what": "browse"}, "whim"),
            character.Did(began - 10, "do", {"what": "tea"}, "whim"),
        ]
        session.talk.happened("the creature went to the window to look out, of its own accord", "whim")
        await asyncio.sleep(0.01)
        assert notes(link) == []  # nobody has said anything yet: it does not begin the talk
        session.talk.heard("こんにちは")
        session.sonic.opus = {"question": "q", "answer": "a", "after": 1}
        session.talk.happened("the creature went to the window to look out, of its own accord", "whim")
        await asyncio.sleep(0.01)
        assert notes(link) == []  # it has an answer of the expert's to say first
        session.sonic.opus = False
        link.fail = True
        session.talk.happened("the creature went to the window to look out, of its own accord", "whim")
        await asyncio.sleep(0.01)
        assert not session.state.unasked and not session.sonic.noticed  # not told: nothing says it was
        assert not session.talk.told  # nor that it knows what happened
        link.fail = False
        quiet_since(time.monotonic())
        session.talk.happened("the creature went to the window to look out, of its own accord", "whim")
        await asyncio.sleep(0.01)
        assert notes(link) == []  # someone has just spoken: let go by
        quiet_since(time.monotonic() - sonic.QUIET - 1)
        session.talk.happened("the creature decided to write", "said")  # what it did because it said so: not news to it
        await asyncio.sleep(0.01)
        assert notes(link) == []
        session.talk.happened("the creature went to the kitchen to make tea, of its own accord", "whim")
        await asyncio.sleep(0.01)
        assert notes(link) == [
            "<system-reminder>1 min ago: to begin with, the creature went to the sofa to read a book\n"
            "30 s ago: the creature went to the bookshelf to pick a book, of its own accord\n"
            "10 s ago: the creature went to the kitchen to make tea, of its own accord\n"
            "latest: the creature went to the kitchen to make tea</system-reminder>"
        ]
        assert session.state.unasked  # what it says of this is not an answer that was waited for
        watched: list[int] = []

        async def oversee() -> None:
            watched.append(1)

        monkeypatch.setattr(session.sonic, "oversee", oversee)
        session.sonic.watch_said()
        assert not watched  # nor one to be looked into for a question let go by
        told: list[dict] = []

        async def keep(data: dict, to: Any = None) -> None:
            told.append(data)

        monkeypatch.setattr(session.room, "send_json", keep)
        directed: list[int] = []
        monkeypatch.setattr(session.talk, "direct", lambda: directed.append(1))
        await session.saying("お茶淹れてくるね")
        assert not directed  # its body is already at what it speaks of: nothing is read into the words
        assert [event["wait_ms"] for event in told if event["type"] == "session.output_transcript.delta"] == [None]
        quiet_since(time.monotonic() - sonic.QUIET - 1)
        session.playback.until = 0
        session.talk.happened("the creature went to the sofa to doze, of its own accord", "whim")
        await asyncio.sleep(0.01)
        assert len(notes(link)) == 1  # not again so soon
        monkeypatch.setattr(sonic, "APART", 0.0)
        session.talk.happened("the creature went to the sofa to doze, of its own accord", "whim")
        await asyncio.sleep(0.01)
        assert notes(link)[1:] == ["<system-reminder>latest: the creature went to the kitchen to make tea</system-reminder>"]  # only what is new to it
        session.speech(False)
        assert not session.state.unasked  # what follows a person's words is an answer again
        session.sonic.watch_said()
        await asyncio.sleep(0.01)
        assert watched == [1]  # and is looked into
        session.unasked()
        await session.sonic.bring({"question": "q", "answer": "a", "after": 1})
        assert not session.state.unasked  # and so is what follows a question put to it in writing

    asyncio.run(scenario())


def put(link: Link) -> list[str]:
    """What people typed that a stream was given."""
    return [e["textInput"]["content"] for e in link.sent if "textInput" in e and e["textInput"]["contentName"].startswith("typed-")]


def test_what_is_typed_is_a_turn_of_its_own_and_is_put_to_the_model_as_said_now(opened):
    async def run():
        session, socket = await begun()
        link, p = cast(Any, session.sonic.current), session.members[0]
        session.give(p)
        link.role, link.fresh = "USER", True
        await session.sonic.written(link, {"content": "ねえ"})
        session.playback.until = time.monotonic() + 5  # it is speaking: cut in on
        await session.typed(p, "  A0042 を調べて\n")
        await asyncio.sleep(0.01)  # the page's own writer
        assert put(link) == ["A0042 を調べて"] and not link.fresh and {"type": "clear"} in socket.got
        await session.sonic.written(link, {"content": "あのね"})  # said, not typed: another turn
        assert [(t["text"], t.get("typed")) for t in session.turns] == [("ねえ", None), ("A0042 を調べて", True), ("あのね", None)]
        assert [row["text"] for row in session.talk.script()][1] == "A0042 を調べて（文字で入力）"
        await asyncio.sleep(0.01)
        shown = [m for m in socket.got if isinstance(m, dict) and m["type"] == "session.input_transcript.delta"]
        assert [(m["delta"], m["turn"]) for m in shown] == [("ねえ", 1), ("A0042 を調べて", 2), ("あのね", 3)]
        for nothing in ("  ", None, 3):
            await session.typed(p, nothing)
        assert len(session.turns) == 3 and len(put(link)) == 1

    asyncio.run(run())


def test_what_is_typed_waits_for_whoever_is_speaking_and_goes_to_the_stream_there_is_then(opened, monkeypatch):
    async def run():
        session, socket = await begun()
        first, p = cast(Link, session.sonic.current), session.members[0]
        session.sonic.hearing = True
        typing = [asyncio.ensure_future(session.typed(p, text)) for text in ("いち", "に")]
        await asyncio.sleep(0.08)
        assert not put(first) and [t["text"] for t in session.turns] == ["いち", "に"]  # kept and shown at once
        await session.sonic.switch()
        await asyncio.gather(*typing)
        assert not put(first) and put(opened[-1]) == ["いち", "に"]
        monkeypatch.setattr(sonic_module, "PATIENCE", 0.1)
        opened[-1].fail = True  # and no other is begun
        await session.typed(p, "さん")
        await asyncio.sleep(0.01)
        assert "書いた文を渡せませんでした" in socket.got[-1]["error"]["message"]

    asyncio.run(run())


def test_what_is_typed_in_a_meeting_is_for_the_model_when_it_names_it_and_until_that_exchange_is_over(opened):
    async def run():
        session, _ = await begun("--sonic-transcribe", "--sonic-gate", "ずんだもん")
        a, b = session.members[0], Participant(cast(Any, Socket()), "B")
        session.members.append(b)
        session.people.update({a.id: a, b.id: b})
        session.room.many = True
        await session.typed(a, "資料を直しました")
        assert not any(put(link) for link in opened) and not session.meeting.gate.open and session.turns[0]["text"] == "資料を直しました"
        await session.typed(a, "ずんだもん、要約して")
        link = cast(Link, session.sonic.current)
        assert session.meeting.gate.open and session.floor.now is a and put(link) == ["A：ずんだもん、要約して"]
        await session.typed(b, "私はあとで見ます")  # not part of A's exchange with it
        await session.typed(a, "もっと短く")
        assert put(link) == ["A：ずんだもん、要約して", "A：もっと短く"]
        assert (session.log.last_user() or {})["text"] == "もっと短く"
        session.meeting.gate.answered = session.sonic.hearing = True
        waiting = asyncio.ensure_future(session.typed(a, "あと一つ"))
        await asyncio.sleep(0.01)
        await session.meeting.step_back("{}")
        assert session.meeting.gate.open  # not while something typed is still to be given
        session.sonic.hearing = False
        await waiting
        assert put(link).pop() == "A：あと一つ"
        assert [t.get("apart", False) for t in session.turns] == [True, False, True, False, False]
        await session.typed(b, "ずんだもん、私にも")  # and now it is B's too
        await session.typed(b, "くわしく")
        assert put(link)[3:] == ["B：ずんだもん、私にも", "B：くわしく"]
        session.meeting.gate.open = False
        session.meeting.shut()
        await session.typed(a, "ありがとう")
        assert not any("ありがとう" in text for one in opened for text in put(one))
        b.muted = True
        await asyncio.gather(session.typed(b, "ずんだもん"), session.typed(b, "続きを"))  # the second while the gate is opening
        assert session.meeting.gate.open and session.floor.now is None  # a muted microphone is nobody's to be given
        assert put(cast(Link, session.sonic.current))[-2:] == ["B：ずんだもん", "B：続きを"]
        session.meeting.gate.open = False
        session.meeting.shut()
        await asyncio.gather(session.typed(a, "ずんだもん"), session.typed(b, "ずんだもん"), session.typed(b, "私も"))  # B's, while A's is opening it
        assert "B：私も" in put(cast(Link, session.sonic.current)) and session.floor.now is a

    asyncio.run(run())
