"""Around the server: what a page may send it, the creature's moves, a room's session, the probe."""

import asyncio
import json
from typing import Any, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from duplex_voice import character, live, probe, remote, server


def test_only_moves_the_page_knows_are_passed_on():
    act = character.ACTS[0]
    assert character.event({"do": act, "go": "kitchen"}) == {"type": "character", "do": act}
    assert character.WHERE["tea"] == "kitchen" and character.WHERE["face"] == "front"  # what is done says where
    assert character.event({"do": act, "expression": "neutral"}) == {"type": "character", "do": act}  # no face named
    assert character.event({"expression": "neutral"}) is None
    given: Any
    for given in ({"do": []}, {"do": {"a": 1}}, {"do": 3, "expression": None}, {"do": "nothing"}, {"go": "kitchen"}, [], "not json", '["a"]'):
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


def test_gpt_lives_creature_is_moved_on_what_passes_between_the_page_and_the_model(monkeypatch):
    async def scenario():
        told: list[dict] = []
        asked: list[list[dict]] = []

        async def send(state):
            told.append(state)

        async def direct(turns):
            asked.append(turns)
            return {"type": "character", "do": "tea"}

        monkeypatch.setattr(character, "direct", direct)
        creature = live.Creature(send)
        await creature.start()
        assert told.pop(0) == {"type": "talk.started", "id": creature.id} and live.TALKS[creature.id] is creature.talk
        assert [(s["to"], s["mode"]) for s in told] == [(None, "life")]
        assert await creature.given("not json") is None and await creature.given("[1]") is None and len(told) == 1
        await creature.given(json.dumps({"type": "session.input_transcript.delta", "delta": "お茶ほしいな"}))
        assert len(told) == 1 and creature.body.last_talk  # spoken to, it goes on with what it is doing
        created = {"type": "session.delegation.created", "delegation": {"id": "d1", "target": "client"}}
        await creature.given(json.dumps(created))
        assert (told[-1]["to"], told[-1]["mode"]) == ("desk", "think")
        await creature.given(json.dumps({"type": "session.output_transcript.delta", "delta": "ちょっと待ってね"}))
        assert told[-1]["to"] == "desk" and not asked  # words to wait by are said from the desk; no sentence has ended
        over = await creature.given(json.dumps({"type": live.OVER, "delegation_id": "d1"}))
        assert over == {"type": live.OVER, "delegation_id": "d1"} and not creature.body.thinking
        await creature.given(json.dumps({"type": "session.output_transcript.delta", "delta": "お茶淹れてくるね。"}))
        assert told[-1]["to"] == "desk" and creature.body.talk_until  # nor does speaking move it
        while creature.director and creature.director.busy:
            await asyncio.sleep(0)
        assert [turn["role"] for turn in asked[0]] == ["user", "assistant"] and asked[0][-1]["text"] == "ちょっと待ってねお茶淹れてくるね。"
        assert (told[-1]["to"], told[-1]["act"], told[-1]["mode"]) == ("kitchen", "tea", "away")
        await creature.given(json.dumps({"type": "session.input_transcript.delta", "delta": "あ" * (live.KEPT + 500)}))
        for k in range(live.ASKED + 3):
            await creature.given(json.dumps({"type": "session.delegation.created", "delegation": {"id": f"q{k}", "target": "client"}}))
        for _ in range(3):  # a turn gone on with, as one too long at once
            await creature.given(json.dumps({"type": "session.input_transcript.delta", "delta": "い" * live.KEPT}))
        last = creature.talk.turns[-1]
        assert (
            len(last["text"]) == len(last["sonic"]) == live.KEPT and last["text"][-1] == "い" and len(creature.asked) <= live.ASKED
        )  # whatever a page sends, so much is kept
        # What happened in the room is kept with what was said, for whoever is asked about the conversation.
        assert "出来事: お茶を淹れるため、キッチンへ向かった" in creature.talk.script()[1]["text"]
        life = creature.talk.life
        await creature.close()
        assert life is not None and life.cancelled() and creature.id not in live.TALKS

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

            self.talk, self.given = Talk(send, haiku=False), brief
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

        there = web.Application()
        there.add_routes([web.get("/sessions", model)])
        args = SimpleNamespace(live_model="gpt-live", pace="normal")
        monkeypatch.setattr(live, "api_key", key)
        async with TestServer(there) as upstream:
            monkeypatch.setattr(live, "SESSIONS", str(upstream.make_url("/sessions")))
            for refused in (Brief("p", "harema", False, None, False, True), Brief("p", "harema", False, "ずんだもん", True, True)):
                with pytest.raises(Unsupported):  # another voice reading for it, a meeting: said before anything is begun
                    await live.Live(cast(Any, Room(refused)), args).open()
            room = Room(Brief("p", "harema", True, None, True, True))
            engine: Speaker = live.Live(cast(Any, room), args)
            await engine.open()
            await engine.tell("窓が割れた")
            await engine.hear(None)  # quiet: nothing is sent
            await engine.hear(bytes(960))
            async with asyncio.timeout(5):
                reason = await engine.failed()
            await asyncio.gather(*room.works)
            await engine.close()
        start = reached[0]["session"]
        assert start["input"] == [  # the user's first, as it takes it
            {"role": "user", "content": [{"type": "input_text", "text": "こんにちは"}]},
            {"role": "assistant", "content": [{"type": "output_text", "text": "どうも"}]},
        ]
        assert "覚え書き" in start["instructions"] and start["audio"]["output"]["voice"] == "harema"
        sent = [(event["type"], event.get("delegation_id"), event.get("content")) for event in reached[1:] if event["type"] != "session.input_audio.append"]
        assert sent == [
            ("session.thinking.append", None, "窓が割れた"),  # known, and not said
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


def test_a_room_that_closes_takes_the_creatures_question_with_it(monkeypatch):
    async def scenario():
        asked: list[str] = []
        told: list[dict] = []
        ended: list[str] = []

        async def direct(turns):
            asked.append(turns[-1]["text"])
            try:
                await asyncio.Event().wait()
            finally:
                ended.append(turns[-1]["text"])

        async def send(event):
            told.append(event)

        monkeypatch.setattr(character, "direct", direct)
        director = character.Director(send)
        director.said([{"role": "assistant", "text": "first"}])
        director.said([{"role": "assistant", "text": "second"}])  # waiting behind the first
        await asyncio.sleep(0)
        await director.close()
        director.said([{"role": "assistant", "text": "third"}])  # the room's last words, as it closes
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
        assert not await let_in(asked("POST", "/api/live/delegate", Origin="https://elsewhere.example"))
        assert await let_in(asked("POST", "/api/live/delegate", Origin="http://127.0.0.1:8787"))
        assert await let_in(asked("GET", "/assets/index.js", Origin="https://elsewhere.example"))  # reading the page is nothing

    asyncio.run(scenario())


@pytest.mark.parametrize("parts", [0, 1])  # the page leaves before anything was written, or in the middle
def test_opus_is_asked_no_further_for_a_page_that_has_left(monkeypatch, parts):
    from aiohttp.test_utils import TestClient, TestServer

    from duplex_voice import expert

    async def scenario():
        begun, closed = asyncio.Event(), asyncio.Event()

        async def think(turns, question="", tell=None):
            try:
                begun.set()
                for _ in range(parts):
                    yield "はい。"
                await asyncio.Event().wait()
            finally:
                closed.set()

        monkeypatch.setattr(expert, "think", think)
        monkeypatch.setattr(live, "GONE", 0.02)
        app = web.Application()
        app.add_routes(live.routes())
        async with TestClient(TestServer(app)) as client:
            response = await client.post("/api/live/delegate", json={"turns": [{"role": "user", "text": "富士山の高さは？"}]})
            if parts:
                assert await response.content.readline() == '{"text": "はい。"}\n'.encode()
            await begun.wait()
            response.close()  # as a page does that ends its call: the request is given up
            async with asyncio.timeout(2):
                await closed.wait()

    asyncio.run(scenario())


def test_opus_is_asked_from_what_this_server_keeps_of_the_conversation_where_the_page_says_which(monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from duplex_voice import expert

    async def scenario():
        shown: list[list[dict]] = []

        async def think(turns, question="", tell=None):
            shown.append(turns)
            yield "はい。"

        async def send(state):
            pass

        monkeypatch.setattr(expert, "think", think)
        creature = live.Creature(send)
        await creature.start()
        await creature.given(json.dumps({"type": "session.input_transcript.delta", "delta": "いま何してるの？"}))
        creature.talk.happened("お茶を淹れるため、キッチンへ向かった", True)
        app = web.Application()
        app.add_routes(live.routes())
        async with TestClient(TestServer(app)) as client:
            page = [{"role": "user", "text": "いま何してるの"}]
            ahead = [*page, {"role": "assistant", "text": "うん"}, {"role": "user", "text": "富士山の高さは？"}]  # words not here yet
            again = [*page, {"role": "assistant", "text": "うん"}, *page]  # the same words once more, not here yet either
            for said in (
                {"turns": page, "talk": creature.id},
                {"turns": page, "talk": "nobody's"},
                {"turns": page},
                {"turns": ahead, "talk": creature.id},
                {"turns": again, "talk": creature.id},
            ):
                assert await (await client.post("/api/live/delegate", json=said)).text() == '{"text": "はい。"}\n'
        await creature.close()
        # Its own record, with what happened in the room; and the page's, where it names none that is kept here, or
        # has more of the conversation than has reached here.
        assert shown == [[{"role": "user", "text": "いま何してるの？\n出来事: お茶を淹れるため、キッチンへ向かった"}], page, page, ahead, again]

    asyncio.run(scenario())


@pytest.mark.filterwarnings("ignore::aiohttp.web.NotAppKeyWarning")
def test_a_runtime_leaves_who_may_come_to_its_door(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("")
    monkeypatch.setattr(server, "WEB", tmp_path)

    async def middlewares(*argv: str) -> int:
        return len(server.application(server.arguments(list(argv))).middlewares)

    assert asyncio.run(middlewares("--sonic")) == asyncio.run(middlewares("--sonic", "--runtime")) + 1
