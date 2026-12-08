"""Around the server: what a page may send it, the creature's moves, a room's session, the probe."""

import asyncio
from typing import Any, cast

import pytest
from aiohttp import web

from duplex_voice import character, live, probe, remote, server


def test_only_moves_the_page_knows_are_passed_on():
    place = next(iter(character.PLACES))
    assert character.event({"go": place}) == {"type": "character", "go": place}
    given: Any
    for given in ({"go": []}, {"go": {"a": 1}}, {"do": 3, "expression": None}, {"go": "nowhere"}, [], "not json", '["a"]'):
        assert character.event(given) is None


def test_a_move_that_could_not_be_told_does_not_come_back_later(monkeypatch):
    async def scenario():
        asked: list[str] = []
        told: list[dict] = []
        gate = asyncio.Event()

        async def direct(turns):
            asked.append(turns[-1]["text"])
            await gate.wait()
            return {"type": "character", "do": turns[-1]["text"]}

        async def send(event):
            if event["do"] == "first":
                raise ConnectionResetError("the page is gone")
            told.append(event)

        monkeypatch.setattr(character, "direct", direct)
        director = character.Director(send)
        director.said([{"role": "assistant", "text": "first"}])
        director.said([{"role": "assistant", "text": "second"}])  # said meanwhile: looked at next
        gate.set()
        while director.busy:
            await asyncio.sleep(0)
        director.said([{"role": "assistant", "text": "third"}])
        while director.busy:
            await asyncio.sleep(0)
        assert asked == ["first", "second", "third"] and [event["do"] for event in told] == ["second", "third"]

    asyncio.run(scenario())


def test_two_rooms_are_two_sessions_whatever_their_names_end_in():
    assert remote.room_session("demo") != remote.room_session("demo-")
    assert remote.room_session("demo") == "duplex-voice-room-4-demo---------"
    assert all(len(remote.room_session(room)) >= 33 for room in ("", "a", "x" * 64))


def test_the_page_makes_a_rooms_session_as_the_scripts_do():
    from pathlib import Path

    page = (Path(__file__).parent.parent / "web/src/direct.ts").read_text()
    assert 'return `duplex-voice-room-${room.length}-${room}`.padEnd(33, "-");' in page


class Request:
    def __init__(self, body: Any) -> None:
        self.body = body

    async def json(self) -> Any:
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


def test_what_a_page_sends_is_an_object_and_its_turns_are_turns():
    async def scenario():
        for body in ([1], "x", None, ValueError("not JSON")):
            with pytest.raises(web.HTTPBadRequest):
                await live._asked(cast(Any, Request(body)))
        assert await live._asked(cast(Any, Request({"a": 1}))) == {"a": 1}

    asyncio.run(scenario())
    good = {"role": "user", "text": "やあ", "more": 1}
    assert live._turns({"turns": [good, "x", {"role": "system", "text": "x"}, {"role": "user"}, {"role": "user", "text": 3}]}) == [
        {"role": "user", "text": "やあ"}
    ]
    assert live._turns({"turns": "x"}) == [] and live._turns({}) == []


def test_a_session_is_made_from_whatever_a_page_names():
    asked = live._config("model", {"voice": ["x"], "persona": 3})
    assert asked["audio"]["output"]["voice"] == live.VOICES[0][0] and live.PERSONA in asked["instructions"]
    assert live._config("model", {"voice": live.VOICES[-1][0]})["audio"]["output"]["voice"] == live.VOICES[-1][0]


class Engine:
    """Stands in for VOICEVOX: refuses at ``refuse`` ("/audio_query" or "/synthesis")."""

    def __init__(self, refuse: str = "") -> None:
        self.refuse, self.called = refuse, 0

    async def call(self, method, path, params=None, body=None) -> bytes:
        self.called += 1
        if path == self.refuse:
            raise RuntimeError("403, message='Forbidden'")
        return b"{}" if path == "/audio_query" else bytes(48000)


def test_the_probe_times_the_engine_the_conversation_reads_with():
    found = asyncio.run(probe.run({}, cast(Any, Engine())))
    assert [timing["seconds_of_voice"] for timing in found["timings"]] == [1.0] * len(probe.PHRASES)


@pytest.mark.parametrize("refuse", ["/audio_query", "/synthesis"])
def test_a_refusal_is_not_timed_as_a_reading(refuse):
    with pytest.raises(RuntimeError):
        asyncio.run(probe.run({}, cast(Any, Engine(refuse))))


@pytest.mark.parametrize("asked", [{"threads": 0}, {"threads": 10_000}, {"threads": "many"}, {"speaker": []}, {}])
def test_what_cannot_be_measured_is_refused_before_anything_is_started(asked, monkeypatch):
    async def never(*_, **__):
        raise AssertionError("an engine was started")

    monkeypatch.setattr(probe.asyncio, "create_subprocess_exec", never)
    with pytest.raises(ValueError, match=r"threads|numbers|VOICEVOX"):
        asyncio.run(probe.run(asked, None))


def test_two_measurements_do_not_start_two_engines_on_the_port(monkeypatch):
    async def scenario():
        running = most = 0

        async def another(threads, speaker):
            nonlocal running, most
            running += 1
            most = max(most, running)
            await asyncio.sleep(0.01)
            running -= 1
            return []

        monkeypatch.setattr(probe, "_another", another)
        await asyncio.gather(*(probe.run({"threads": 1}, None) for _ in range(3)))
        assert most == 1

    asyncio.run(scenario())


def test_a_voice_that_does_not_come_is_said_with_the_reason(monkeypatch):
    async def scenario():
        async def at_once(waiting, seconds):
            waiting.close()
            raise TimeoutError

        monkeypatch.setattr(server.asyncio, "wait_for", at_once)
        app: Any = {"tts": object(), "ready": asyncio.Event(), "voiceless": "ClientResponseError: 403, message='Forbidden'"}
        with pytest.raises(web.HTTPServiceUnavailable) as refused:
            await server._voiced(app)
        assert "403" in (refused.value.text or "")
        await server._voiced(cast(Any, {"ready": asyncio.Event()}))  # no VOICEVOX to wait for: Nova Sonic's own voice

    asyncio.run(scenario())


def test_the_probe_is_open_only_where_it_was_asked_for():
    class Asked:
        can_read_body = True

        def __init__(self, probe: bool) -> None:
            self.app = {"args": server.arguments(["--sonic", "--runtime", *(["--probe"] if probe else [])])}

        async def json(self) -> Any:
            return {"op": "probe", "speaker": "x"}

    async def scenario():
        closed = await server._invocations(cast(Any, Asked(False)))
        opened = await server._invocations(cast(Any, Asked(True)))
        assert closed.status == 403 and opened.status == 400  # refused at the door; let in, and told what it asked wrongly

    asyncio.run(scenario())


def test_what_the_server_began_is_ended_with_it(monkeypatch):
    async def scenario():
        ended: list[str] = []

        async def going(name: str) -> None:
            try:
                await asyncio.Event().wait()
            finally:
                ended.append(name)

        class Engine:
            def __init__(self) -> None:
                self.asked, self.killed = 0, False

            def poll(self):
                return None

            def terminate(self) -> None:
                self.asked += 1

            def wait(self, within=None):
                if within is not None and not self.killed:
                    raise server.subprocess.TimeoutExpired("voicevox", within)
                return 0

            def kill(self) -> None:
                self.killed = True

        engine = Engine()
        app: dict = {"clips": {3: asyncio.ensure_future(going("clips"))}, "engine": engine}
        for name in ("watchdog", "engine_wait", "warm"):
            app[name] = asyncio.ensure_future(going(name))
        await asyncio.sleep(0)
        await server._stop(cast(Any, app))
        assert sorted(ended) == ["clips", "engine_wait", "warm", "watchdog"]
        assert engine.asked == 1 and engine.killed  # asked to end, and made to when it did not

    asyncio.run(scenario())
