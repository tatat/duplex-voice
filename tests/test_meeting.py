"""A meeting: the model hears whoever names it, until the exchange is over."""

import asyncio
from typing import Any, cast

import pytest
from test_session import MEETING, Ears, Link, Socket, begun, opened  # noqa: F401 - a fixture

from duplex_voice.room import meeting as meeting_module
from duplex_voice.room import session as session_module
from duplex_voice.room.rooms import Participant
from duplex_voice.room.session import Session

FRAME = b"\x01\x00" * 480  # 20 ms of a microphone


async def meeting(monkeypatch) -> tuple[Session, Participant, Participant]:
    """Two people in a meeting, and the model listening to nobody."""
    monkeypatch.setattr(session_module, "TranscribeSession", Ears)
    session, _ = await begun(*MEETING)
    a, b = session.members[0], Participant(cast(Any, Socket()), "B")
    session.members.append(b)
    session.people.update({a.id: a, b.id: b})
    session.room.many = True
    return session, a, b


async def until(what) -> None:
    async with asyncio.timeout(3):
        while not what():
            await asyncio.sleep(0.01)


def given(link: Link) -> int:
    """How many frames of somebody's microphone (and not silence) a stream was given."""
    import base64

    return sum(base64.b64decode(event["audioInput"]["content"]) == FRAME for event in link.sent if "audioInput" in event)


def test_whoever_names_the_model_is_heard_from_where_the_utterance_began_and_nobody_else_is(opened, monkeypatch):  # noqa: F811
    async def run():
        session, a, b = await meeting(monkeypatch)
        for _ in range(5):
            await session.hear(a, FRAME)
            await session.hear(b, FRAME)
        assert not any(given(link) for link in opened) and not session.attending
        now = b.at()
        session.by_ear(a, 0.0, 0.05, "資料の件ですが", False)
        assert not session.calling
        session.by_ear(b, now - 0.02, now, "ずんだもん、", True)
        assert session.calling
        session.by_ear(b, now - 0.02, now, "ずんだもん、教えて", True)  # heard again as it goes on: called once
        await until(lambda: session.attending)
        link = cast(Link, session.sonic.current)
        assert session.whose() is b and given(link) == 5
        await session.hear(a, FRAME)
        assert given(link) == 5
        await session.hear(b, FRAME)
        assert given(link) == 6

    asyncio.run(run())


def test_the_model_steps_back_once_it_has_answered_and_not_before(opened, monkeypatch):  # noqa: F811
    async def run():
        session, _, b = await meeting(monkeypatch)
        session.by_ear(b, 0.0, 0.1, "ずんだもん", False)
        await until(lambda: session.attending)
        refused = await session.called("step_back", '{"reason": "礼"}')
        assert "Answer aloud" in cast(dict, refused)["error"] and session.attending
        await session.saying("なんなのだ？")
        assert await session.called("step_back", '{"reason": "礼"}') is None
        assert not session.attending and session.floor.now is None
        link = cast(Link, session.sonic.current)
        before = given(link)
        await session.hear(b, FRAME)
        assert given(link) == before  # only listened to from here on

    asyncio.run(run())


def test_an_exchange_in_which_nobody_says_more_is_over(opened, monkeypatch):  # noqa: F811
    async def run():
        monkeypatch.setattr(meeting_module, "LINGER", 0.3)
        session, _, b = await meeting(monkeypatch)
        watching = session.spawn(session.meeting.watch())
        session.by_ear(b, 0.0, 0.1, "ずんだもん", False)
        await until(lambda: session.attending)
        session.sonic.hearing = True  # b goes on talking
        await asyncio.sleep(0.7)
        assert session.attending
        session.sonic.hearing = False
        await until(lambda: not session.attending)
        assert session.floor.now is None and not watching.done()

    asyncio.run(run())


@pytest.mark.parametrize("gone", ["left", "ended"])
def test_a_call_that_comes_to_nothing_leaves_the_meeting_as_it_was(opened, monkeypatch, gone):  # noqa: F811
    async def run():
        session, _, b = await meeting(monkeypatch)
        session.by_ear(b, 0.0, 0.1, "ずんだもん", False)
        calls = list(session.working)
        assert calls
        if gone == "left":
            await session.leave(b)
            await asyncio.gather(*calls)
            assert not session.attending
        else:
            await session.meeting.switch(False)
            await asyncio.gather(*calls)
            assert session.attending and session.brief().meeting is None  # a talk again, in which everyone is heard
        assert session.floor.now is None

    asyncio.run(run())
