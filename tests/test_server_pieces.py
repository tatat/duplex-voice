"""Around the server: what a page may send it, the creature's moves, a room's session, the probe."""

import asyncio
import json
from typing import Any, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from conftest import RUNTIME, room, shelf

from duplex_voice import arguments, character, live, probe, remote, server, startup


def test_only_moves_the_page_knows_are_passed_on():
    definition = room().definition
    assert character.event(definition, {"do": "tea", "go": "kitchen"}) == {"type": "character", "do": {"what": "tea"}}
    assert character.event(definition, {"do": "tea", "expression": "neutral"}) == {"type": "character", "do": {"what": "tea"}}  # not a face there is
    assert character.event(definition, '{"expression": "happy"}') == {"type": "character", "expression": {"as": "happy"}}
    assert character.event(definition, {"expression": "neutral"}) is None
    given: Any
    for given in ({"do": []}, {"do": {"a": 1}}, {"do": 3, "expression": None}, {"do": "nothing"}, {"go": "kitchen"}, [], "not json", '["a"]'):
        assert character.event(definition, given) is None


def test_a_move_that_could_not_be_told_does_not_come_back_later(monkeypatch):
    async def scenario():
        asked: list[str] = []
        told: list[dict] = []
        gate = asyncio.Event()

        async def direct(turns, definition):
            asked.append(turns[-1]["text"])
            await gate.wait()
            return {"type": "character", "do": turns[-1]["text"]}

        async def send(event):
            if event["do"] == "first":
                raise ConnectionResetError("the page is gone")
            told.append(event)

        monkeypatch.setattr(character, "direct", direct)
        definition = room().definition
        director = character.Director(send, lambda: definition)
        director.said([{"role": "assistant", "text": "first"}], 1)
        director.said([{"role": "assistant", "text": "second"}], 1)  # said meanwhile: looked at next
        gate.set()
        while director.busy:
            await asyncio.sleep(0)
        director.said([{"role": "assistant", "text": "third"}], 1)
        while director.busy:
            await asyncio.sleep(0)
        assert asked == ["first", "second", "third"] and [event["do"] for event in told] == ["second", "third"]

    asyncio.run(scenario())


@pytest.mark.filterwarnings("ignore::aiohttp.web.NotAppKeyWarning")
def test_gpt_live_as_a_rooms_engine_is_told_the_talk_so_far_and_passes_the_experts_answer_on(monkeypatch):
    from types import SimpleNamespace

    from aiohttp.test_utils import TestServer

    from duplex_voice.speaker import Brief, Speaker, Unsupported
    from duplex_voice.talk import Talk

    class Room:
        """Stands in for the conversation the engine talks in."""

        def __init__(self, brief: Brief) -> None:
            async def send(state) -> None: ...

            self.talk, self.given = Talk(send, shelf()), brief
            self.said: list[tuple] = []
            self.works: list[asyncio.Future] = []

        def brief(self) -> Brief:
            return self.given

        def told(self):
            return [{"role": "assistant", "text": "やあ"}, {"role": "user", "text": "こんにちは"}, {"role": "assistant", "text": "どうも"}], "覚え書き"

        def whose(self):
            return None

        def speech(self, began, who=None) -> None:
            self.said.append(("over",))

        async def heard(self, text, who=None) -> None:
            self.said.append(("heard", text))

        async def saying(self, text, asked=None) -> None:
            self.said.append(("saying", text, asked))

        async def voice(self, pcm) -> None:
            self.said.append(("voice", pcm))

        async def think(self, question):
            self.said.append(("asked",))
            yield "3776 m"
            yield "日本一"

        def tell(self, text, key="", done=False) -> None: ...

        def unasked(self, on=True) -> None: ...

        def direct(self, answer) -> None:
            self.said.append(("answer", answer))

        def spawn(self, work):
            self.works.append(asyncio.ensure_future(work))
            return self.works[-1]

    async def scenario():
        reached: list[dict] = []

        async def model(request: web.Request) -> web.WebSocketResponse:
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            reached.append(await ws.receive_json())  # session.start
            await ws.send_json({"type": "session.started", "session": {"id": "s1"}})
            async for message in ws:
                reached.append(json.loads(message.data))
                kind = reached[-1]["type"]
                if kind == "session.input_audio.append":
                    # Handed over before the words of the question are written, as it may be.
                    await ws.send_json({"type": "session.delegation.created", "delegation": {"id": "d1", "target": "client"}})
                    await asyncio.sleep(0.1)
                    await ws.send_json({"type": "session.input_transcript.delta", "delta": "富士山の高さは？"})
                elif kind == "session.commentary.append" and reached[-1]["content"] == "日本一":
                    await ws.send_json({"type": "session.output_audio.delta", "delta": "AAA="})
                    for delta in ("3776メー", "トルだよ。日", "本一"):
                        await ws.send_json({"type": "session.output_transcript.delta", "delta": delta})
                    await ws.send_json({"type": "session.closed", "reason": "expired"})
            return ws

        async def key() -> str:
            return "key"

        async def begin(request: web.Request) -> web.Response:
            reached.append({"type": "begun", **(await request.json())})
            return web.json_response({"session": {"id": "s2"}, "transport": {"type": "webrtc", "sdp": "its answer"}})

        async def attached(request: web.Request) -> web.WebSocketResponse:
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json({"type": "session.started", "session": {"id": request.match_info["id"]}})
            await ws.send_json({"type": "session.output_audio.delta", "delta": "AAA="})  # shown here too: the page has it
            await ws.send_json({"type": "session.input_transcript.delta", "delta": "やあ"})
            async for message in ws:
                reached.append({"attached": request.match_info["id"], **json.loads(message.data)})
                await ws.send_json({"type": "session.closed", "reason": "left"})
            return ws

        there = web.Application()
        there.add_routes([web.get("/sessions", model), web.post("/sessions", begin), web.get("/sessions/{id}/attach", attached)])
        args = SimpleNamespace(live_model="gpt-live", pace="normal")
        monkeypatch.setattr(live, "api_key", key)
        async with TestServer(there) as upstream:
            monkeypatch.setattr(live, "SESSIONS", str(upstream.make_url("/sessions")))
            for refused in (Brief("p", "harema", False, None, False, True, None), Brief("p", "harema", False, "ずんだもん", True, True, None)):
                with pytest.raises(Unsupported):  # another voice reading for it, a meeting: said before anything is begun
                    await live.Live(cast(Any, Room(refused)), args).open()
            room = Room(Brief("p", "harema", True, None, True, True, None))
            engine: Speaker = live.Live(cast(Any, room), args)
            await engine.open()
            await engine.tell("窓が割れた")
            await engine.typed("A0042", SimpleNamespace(name="花子"))
            await engine.hear(None)  # quiet: nothing is sent
            await engine.hear(bytes(960))
            async with asyncio.timeout(5):
                reason = await engine.failed()
            await asyncio.gather(*room.works)
            await engine.close()
            # Over WebRTC: the page's offer begins the session, its answer is the page's, and this server attaches.
            direct = Room(Brief("p", "harema", False, None, True, True, "the offer"))
            engine = live.Live(cast(Any, direct), args)
            await engine.open()
            await engine.hear(bytes(960))  # the page's voice goes by itself: none from here
            await engine.tell("窓が割れた")
            async with asyncio.timeout(5):
                await engine.failed()
            await engine.close()
            begun, added = reached[-2:]
            assert begun["transport"] == {"type": "webrtc", "sdp": "the offer"} and "format" not in begun["session"]["audio"]
            assert (added["attached"], added["type"], added["content"]) == ("s2", "session.thinking.append", "窓が割れた")
            assert direct.said == [("answer", "its answer"), ("heard", "やあ"), ("over",)]  # and none of its voice
            del reached[-2:]
        start = reached[0]["session"]
        assert start["input"] == [  # the user's first, as it takes it
            {"role": "user", "content": [{"type": "input_text", "text": "こんにちは"}]},
            {"role": "assistant", "content": [{"type": "output_text", "text": "どうも"}]},
        ]
        assert "覚え書き" in start["instructions"] and start["audio"]["output"]["voice"] == "harema"
        sent = [(event["type"], event.get("delegation_id"), event.get("content")) for event in reached[1:] if event["type"] != "session.input_audio.append"]
        assert sent == [
            ("session.thinking.append", None, "窓が割れた"),  # known, and not said
            ("session.thinking.append", None, '花子 (one of the people in the room) typed in the chat: "A0042". Reply aloud now.'),
            ("session.commentary.append", "d1", "3776 m"),  # as each part came
            ("session.commentary.append", "d1", "日本一"),
        ]
        asked = {"question": "", "answer": "3776 m日本一"}
        assert room.said == [
            ("heard", "富士山の高さは？"),
            ("over",),
            ("asked",),  # of the expert, once the question had been written
            ("voice", b"\x00\x00"),
            ("saying", "3776メートルだよ。", asked),  # a sentence at a time, and the first of them the expert's
            ("saying", "日本一", None),  # what was left when the session closed
        ]
        assert "expired" in str(reason) and room.talk.waiting == 0

    asyncio.run(scenario())


def test_two_rooms_are_two_sessions_whatever_their_names_end_in():
    assert remote.room_session("demo") != remote.room_session("demo-")
    assert remote.room_session("demo") == "duplex-voice-room-4-demo---------"
    assert all(len(remote.room_session(room)) >= 33 for room in ("", "a", "x" * 64))


def test_the_page_makes_a_rooms_session_as_the_scripts_do():
    from pathlib import Path

    page = (Path(__file__).parent.parent / "web/src/direct.ts").read_text()
    assert 'return `duplex-voice-room-${room.length}-${room}`.padEnd(33, "-");' in page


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
            self.app = {"args": arguments.parse([*RUNTIME, *(["--probe"] if probe else [])])}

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
                    raise startup.subprocess.TimeoutExpired("voicevox", within)
                return 0

            def kill(self) -> None:
                self.killed = True

        engine = Engine()
        app: dict = {"clips": {3: asyncio.ensure_future(going("clips"))}, "voicevox": engine}
        for name in ("watchdog", "engine_wait", "warm"):
            app[name] = asyncio.ensure_future(going(name))
        await asyncio.sleep(0)
        await startup.stop(cast(Any, app))
        assert sorted(ended) == ["clips", "engine_wait", "warm", "watchdog"]
        assert engine.asked == 1 and engine.killed  # asked to end, and made to when it did not

    asyncio.run(scenario())


@pytest.mark.filterwarnings("ignore::aiohttp.web.NotAppKeyWarning")
def test_a_voicevox_started_here_leaves_the_pipeline_to_begin_conversations_and_is_ended_with_the_server(tmp_path, monkeypatch):
    began: list[Any] = []

    class Process:
        def __init__(self, command, **_) -> None:
            self.command, self.ended = command, False
            began.append(self)

        def poll(self):
            return None

        def terminate(self) -> None:
            self.ended = True

        def wait(self, within=None):
            return 0

    async def version() -> str:
        if not began:
            raise ConnectionError("not running")
        return "0.25"

    async def scenario(*argv: str) -> None:
        app = server.application(arguments.parse(["--asr", "transcribe", "--pages", str(tmp_path), *argv]))
        make = app["engine"]
        monkeypatch.setattr(app["tts"], "version", version)
        app["shelf"] = None  # (its pages are not given out here)
        await startup.start(app)
        assert app["engine"] is make  # what a room makes its engine with (room/handler.py)
        await startup.stop(app)

    monkeypatch.setattr(startup.subprocess, "Popen", Process)
    asyncio.run(scenario("--engine", "/voicevox/run"))
    assert [(one.command[0], one.ended) for one in began] == [("/voicevox/run", True)]
    asyncio.run(scenario())  # answering already: none is started, and there is none to end
    assert len(began) == 1


def test_a_room_that_closes_takes_the_creatures_question_with_it(monkeypatch):
    async def scenario():
        asked: list[str] = []
        told: list[dict] = []
        ended: list[str] = []

        async def direct(turns, definition):
            asked.append(turns[-1]["text"])
            try:
                await asyncio.Event().wait()
            finally:
                ended.append(turns[-1]["text"])

        async def send(event):
            told.append(event)

        monkeypatch.setattr(character, "direct", direct)
        definition = room().definition
        director = character.Director(send, lambda: definition)
        director.said([{"role": "assistant", "text": "first"}], 1)
        director.said([{"role": "assistant", "text": "second"}], 1)  # waiting behind the first
        await asyncio.sleep(0)
        await director.close()
        director.said([{"role": "assistant", "text": "third"}], 1)  # the room's last words, as it closes
        await asyncio.sleep(0)
        assert asked == ["first"] and ended == ["first"] and not told and not director.busy


def asked(method: str, path: str, **headers: str) -> web.Request:
    return make_mocked_request(method, path, headers={"Host": "127.0.0.1:8787", **headers})


def test_only_this_servers_own_page_may_open_its_sockets_and_post_to_it():
    async def scenario():
        async def handler(request):
            return web.Response(text="let in")

        async def let_in(request: web.Request) -> bool:
            try:
                return (await server._same_origin(request, handler)).text == "let in"
            except web.HTTPForbidden:
                return False

        socket = {"Upgrade": "websocket", "Connection": "Upgrade"}
        assert await let_in(asked("GET", "/ws", Origin="http://127.0.0.1:8787", **socket))  # its own page
        assert await let_in(asked("GET", "/ws", **socket))  # a script: no browser, no Origin
        assert not await let_in(asked("GET", "/ws", Origin="https://elsewhere.example", **socket))
        assert not await let_in(asked("GET", "/ws", Origin="http://127.0.0.1:9999", **socket))  # another server on this machine
        assert not await let_in(asked("GET", "/ws", Origin="null", **socket))  # a page from a file, or boxed in
        assert not await let_in(asked("POST", "/api/probe", Origin="https://elsewhere.example"))
        assert await let_in(asked("POST", "/api/probe", Origin="http://127.0.0.1:8787"))
        assert await let_in(asked("GET", "/assets/index.js", Origin="https://elsewhere.example"))  # reading the page is nothing

    asyncio.run(scenario())


@pytest.mark.filterwarnings("ignore::aiohttp.web.NotAppKeyWarning")
def test_a_runtime_leaves_who_may_come_to_its_door(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("")
    monkeypatch.setattr(arguments, "WEB", tmp_path)

    async def middlewares(*argv: str) -> int:
        return len(server.application(arguments.parse(["--pages", str(tmp_path / "pages"), *argv])).middlewares)

    assert asyncio.run(middlewares("--sonic")) == asyncio.run(middlewares(*RUNTIME)) + 1


@pytest.mark.filterwarnings("ignore::aiohttp.web.NotAppKeyWarning")
def test_a_conversation_has_one_way_for_its_voice_and_a_page_that_brings_another_is_not_let_in(monkeypatch):
    from types import SimpleNamespace

    import aiohttp
    from aiohttp.test_utils import TestClient, TestServer

    from duplex_voice.room import handler

    class Session:
        """Stands in for the conversation: goes on until it is cancelled."""

        def __init__(self, room, asked, args, kind, shelf, store) -> None:
            self.room = room

        async def run(self) -> None:
            await asyncio.Event().wait()

    async def scenario():
        monkeypatch.setattr(handler, "Session", Session)
        monkeypatch.setattr(handler, "ROOMS", {})
        app = web.Application()
        app["args"] = SimpleNamespace(runtime=False)
        app["shelf"] = app["engine"] = None
        app.add_routes([web.get("/ws", handler.socket)])
        async with TestClient(TestServer(app)) as client:

            async def comes(room: str, **asked) -> tuple[Any, Any]:
                ws = await client.ws_connect(f"/ws?room={room}")
                await ws.send_json({"type": "start", **asked})
                await asyncio.sleep(0.05)
                return ws, handler.ROOMS.get(room)

            async def refused(ws) -> bool:
                return "入れません" in (await ws.receive_json())["error"]["message"] and (await ws.receive()).type == aiohttp.WSMsgType.CLOSE

            first, direct = await comes("r", sdp="an offer")
            assert direct.direct and direct.inbox.qsize() == 1
            through, same = await comes("r")  # through the server, into a room whose voice does not go that way
            assert await refused(through) and same is direct and direct.inbox.qsize() == 1
            again, another = await comes("r", sdp="another offer")  # an offer begins its own, whatever was there
            assert another is not direct and another.direct and another.inbox.qsize() == 1
            one, shared = await comes("w")
            two, still = await comes("w")
            assert still is shared and not shared.direct and shared.inbox.qsize() == 2
            offering, kept = await comes("w", sdp="an offer")  # and with an offer into a room that others share
            assert await refused(offering) and kept is shared and shared.inbox.qsize() == 2
            # A page's second input comes only into a room somebody is in, and is known as what it is, whoever brings it.
            early, none = await comes("c", extra=True)
            assert "会話が始まっている部屋" in (await early.receive_json())["error"]["message"] and none is None
            shared.members.append(shared.inbox.get_nowait()[0])
            another.members.append(another.inbox.get_nowait()[0])
            posing, kept = await comes("r", extra=True, sdp="an offer")  # nor does it begin one in another's place
            assert "会話が始まっている部屋" in (await posing.receive_json())["error"]["message"] and kept is another
            extra, still = await comes("w", extra=True, name="だれか")
            joined = [shared.inbox.get_nowait()[0] for _ in range(2)][-1]
            assert still is shared and joined.extra and joined.name == handler.EXTRA and not shared.members[0].extra
            for room in (direct, another, shared):
                room.task.cancel()
            for ws in (first, again, one, two, early, posing, extra):
                await ws.close()

    asyncio.run(scenario())
