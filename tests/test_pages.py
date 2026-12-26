"""The pages written in a conversation: written a file at a time by the expert, shown in every page's frame, and
given out at an origin of their own."""

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from conftest import room
from test_expert import Opus, Reply, results
from test_files import answered, call
from yarl import URL

from duplex_voice import character, expert, pages, voice
from duplex_voice.speaker import Unsupported
from duplex_voice.talk import Talk

TANK: dict[str, Any] = {
    "name": "タコの水槽",
    "describe": "あなたは水槽に住むタコ。泳ぐ、岩かげに隠れることができる。",
    "ops": {"go": {"say": "行く", "args": {"to": {"enum": ["swim", "hide"], "words": {"hide": "behind the rock"}}}, "told": "the octopus went {to}"}},
    "begin": {"op": "go", "args": {"to": "swim"}},
    "idle": [{"op": "go", "args": {"to": "hide"}}],
    "on": {"asking": {"op": "go", "args": {"to": "hide"}}},
}
INDEX = '<!doctype html><script src="../stage.js"></script><script src="scene.js"></script>'


def talk_with(tmp_path) -> tuple[Talk, list[dict]]:
    sent: list[dict] = []

    async def send(event: dict) -> None:
        sent.append(event)

    return Talk(send, pages.Shelf(tmp_path, "http://127.0.0.1:9/"), room="room1"), sent


def test_a_draft_begins_as_the_page_the_app_comes_with_and_can_be_shown_as_it_is(tmp_path):
    draft = pages.Draft(pages.Shelf(tmp_path, "http://pages.test:1"), "room1")
    draft.begin()
    assert draft.names() == ["creature.js", "definition.json", "index.html", "notes.md", "plan.js", "room.js"]
    assert draft.read("notes.md").startswith("# The small room")
    page = draft.show()
    assert page.definition == room().definition
    shown = draft.home / "1"
    assert sorted(path.name for path in shown.iterdir()) == ["creature.js", "definition.json", "index.html", "plan.js", "room.js"]
    assert all((shown / name).read_text() == (pages.START / name).read_text() for name in draft.names(notes=False))
    # There is something there: it is not begun again. Notes alone are kept, and the page put beside them.
    draft.write("plan.js", "const PLAN = {};")
    draft.begin()
    assert draft.read("plan.js") == "const PLAN = {};"
    # Put back: the page and its notes are the app's again, and whatever else lay there is gone. What was shown stays.
    draft.write("extra.js", "x")
    draft.write("notes.md", "# changed")
    changed = draft.show()
    (draft.dir / "link.js").symlink_to(tmp_path / "key")
    (draft.dir / "stray").mkdir()
    draft.reset()
    assert sorted(path.name for path in draft.dir.iterdir()) == ["creature.js", "definition.json", "index.html", "notes.md", "plan.js", "room.js"]
    assert all(draft.read(name) == (pages.START / name).read_text() for name in draft.names())
    assert changed.url.endswith("/2/index.html") and (draft.home / "2" / "plan.js").read_text() == "const PLAN = {};"
    assert (draft.home / "2" / "extra.js").read_text() == "x" and (shown / "plan.js").read_text() == (pages.START / "plan.js").read_text()
    assert sorted(path.name for path in draft.home.iterdir()) == ["1", "2", "draft"] and draft.show().url.endswith("/3/index.html")
    other = pages.Draft(draft.shelf, "room2")
    other.write("notes.md", "# mine")
    other.begin()
    assert other.read("notes.md") == "# mine" and "room.js" in other.names()


def test_a_page_is_written_a_file_at_a_time_and_shown_as_a_copy_that_stays_as_it_was(tmp_path):
    shelf = pages.Shelf(tmp_path, "http://pages.test:1/")
    draft, other = pages.Draft(shelf, "room1"), pages.Draft(shelf, "room2")
    assert draft.names() == [] and draft.home != other.home and "room1" not in str(draft.home)
    for name in ("../x.js", "a/b.js", ".env", "x.py", "X.js", "x", "x.html.exe", "readme.md", 5):
        with pytest.raises(pages.Unfit):
            draft.write(name, "x")
    assert [path.name for path in tmp_path.rglob("*")] == ["key"]  # nothing but what the addresses are made with
    draft.write("scene.js", "draw()")
    with pytest.raises(pages.Unfit, match="no such file"):
        draft.read("other.js")
    with pytest.raises(pages.Unfit, match="at most"):
        draft.write("big.js", "x" * (pages.SIZE + 1))
    with pytest.raises(pages.Unfit):
        draft.write("n.js", b"x")
    # Not shown until all it needs is there, and as it is asked for.
    for said, then in (
        ("definition.json has not been written", lambda: draft.write("definition.json", "{")),
        ("index.html has not been written", lambda: draft.write("index.html", "<!doctype html>")),
        ("definition.json: ", lambda: draft.write("definition.json", "{}")),
        ("ops: 1 to 8", lambda: draft.write("definition.json", json.dumps(TANK))),
        ("does not load ../stage.js", lambda: draft.write("index.html", INDEX.replace("../stage.js", "../../stage.js"))),
        ("does not load ../stage.js", lambda: draft.write("index.html", INDEX)),
    ):
        with pytest.raises(pages.Unfit, match=said):
            draft.show()
        then()
    first = draft.show()
    assert first.url == f"http://pages.test:1/{draft.home.name}/1/index.html" and first.definition.name == "タコの水槽"
    draft.write("scene.js", "draw(2)")
    second = draft.show()
    assert second.url.endswith("/2/index.html")
    assert (draft.home / "1" / "scene.js").read_text() == "draw()" and (draft.home / "2" / "scene.js").read_text() == "draw(2)"
    assert draft.names() == ["definition.json", "index.html", "scene.js"] and other.names() == []
    for n in range(pages.FILES - 3):
        draft.write(f"f{n}.js", "")
    with pytest.raises(pages.Unfit, match="at most"):
        draft.write("more.js", "")
    draft.write("scene.js", "draw(3)")  # one there is can still be written again


def test_the_pages_written_are_given_out_with_what_they_may_reach_and_nothing_else_is(tmp_path):
    async def go():
        shelf = pages.Shelf(tmp_path, "http://pages.test:1")
        draft = pages.Draft(shelf, "room1")
        for name, text in (("definition.json", json.dumps(TANK)), ("index.html", INDEX), ("scene.js", "draw()")):
            draft.write(name, text)
        page = draft.show()
        (tmp_path / "secret.js").write_text("no")
        (draft.home / "1" / "link.js").symlink_to(tmp_path / "secret.js")
        (draft.dir / "link.js").symlink_to(tmp_path / "secret.js")
        with pytest.raises(pages.Unfit):
            draft.read("link.js")
        with pytest.raises(pages.Unfit):
            draft.write("link.js", "x")
        assert (tmp_path / "secret.js").read_text() == "no" and "link.js" not in draft.names()
        assert not (pages.Draft(shelf, "room1").show() and (draft.home / "2" / "link.js").exists())
        async with TestClient(TestServer(shelf.app())) as client:
            path = page.url.removeprefix("http://pages.test:1")
            got = await client.get(path)
            assert got.status == 200 and await got.text() == INDEX and got.headers["Content-Type"] == "text/html; charset=utf-8"
            policy = got.headers["Content-Security-Policy"]
            assert (
                "default-src 'none'" in policy
                and "connect-src 'self'" in policy
                and "worker-src 'none'" in policy
                and "webrtc 'block'" in policy
                and "http" not in policy
            )
            assert got.headers["X-Content-Type-Options"] == "nosniff"
            script = await client.get(path.replace("index.html", "scene.js"))
            assert await script.text() == "draw()" and script.headers["Content-Type"] == "text/javascript; charset=utf-8"
            home = draft.home.name
            assert "window.stage" in await (await client.get(f"/{home}/stage.js")).text()
            for other in (
                f"/{home}/draft/scene.js",
                f"/{home}/3/scene.js",
                f"/{home}/01/scene.js",
                f"/{home}/1/link.js",
                f"/{home}/1/",
                URL(f"/{home}/1/%2e%2e/%2e%2e/secret.js", encoded=True),
                URL(f"/{home}/1/..%2fdraft%2fscene.js", encoded=True),
                "/secret.js",
                "/stage.js",
                f"/{home}/lib/missing.js",
                f"/{home}/secret.js",
                "/room1/1/scene.js",
                "/definition.json",
            ):
                assert (await client.get(other)).status == 404, other
            assert (await client.post(path)).status == 405

    asyncio.run(go())


def test_another_page_is_shown_from_then_on_with_what_it_has_and_the_record_tells_of_both(tmp_path, monkeypatch):
    async def go():
        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        clock, pause = [1000.0], asyncio.sleep
        monkeypatch.setattr(character.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(character.asyncio, "sleep", lambda seconds: pause(0))
        monkeypatch.setattr(character.random, "random", lambda: 0.0)
        body = character.Body(send, [], page=room())
        clock[0] += 5
        await body.move({"do": {"what": "tea"}, "expression": {"as": "happy"}})
        await body.asking(True)  # the expert is asked, and writes a page
        clock[0] += 60
        tank = pages.Page("http://pages.test:1/x/1/index.html", pages.definition(TANK))
        sent.clear()
        await body.show(tank)
        assert body.page is tank and body.definition.name == "タコの水槽"
        state, asked = sent
        # Every page is told all there is of the new one: that it began, and that the expert is being asked still.
        assert state["type"] == "stage.events" and state["page"] == {"url": tank.url, "name": "タコの水槽"} and state["now"] == 65.0
        assert state["events"] == [
            {"at": 65.0, "kind": "app", "name": "asking", "on": True},
            {"at": 65.0, "kind": "op", "name": "go", "args": {"to": "swim"}, "why": "begin"},
        ]
        assert asked["event"] == {"at": 65.0, "kind": "op", "name": "go", "args": {"to": "hide"}, "why": "asked"}  # what the new page has for it
        assert body.now() == "the octopus went behind the rock"
        # What the old page had is not the new one's: neither done, nor counted as how things are.
        await body.move({"do": {"what": "read"}, "go": {"to": "swim"}})
        assert [did.op for did in body.done()] == ["go", "go", "go"] and body.now() == "the octopus went swim"
        assert body.state()["events"][-1]["args"] == {"to": "swim"} and len(body.state()["events"]) == 4
        # The record tells of all of it, each in the words of the page it was done in.
        assert [line for _, line in body.taken()] == [
            "to begin with, the creature went to the sofa to read a book",
            "the creature went to the kitchen to make tea",
            "the creature went to the desk to look something up, while the expert is asked",
            "the page the user sees was changed: the creature and its place are now タコの水槽",
            "to begin with, the octopus went swim",
            "the octopus went behind the rock, while the expert is asked",
            "the octopus went swim",
        ]
        # Its own life goes on with what the new page lets it do.
        await body.asking(False)
        life = asyncio.ensure_future(body.live())
        clock[0] += 60
        for _ in range(3):
            await pause(0)
        life.cancel()
        await asyncio.gather(life, return_exceptions=True)
        assert sent[-1]["event"] == {"at": 125.0, "kind": "op", "name": "go", "args": {"to": "hide"}, "why": "whim"}

    asyncio.run(go())


def test_whoever_writes_the_page_is_asked_from_the_talk_takes_in_what_is_asked_meanwhile_and_says_what_it_made(tmp_path, monkeypatch):
    async def go():
        talk, sent = talk_with(tmp_path)
        reshaped: list[str] = []
        reported: list[str] = []
        talk.reshaped = lambda: reshaped.append(talk.body.definition.name)
        talk.reported = reported.append
        talk.named = {"do": 3}
        assert talk.writer and talk.draft
        gate, reached = asyncio.Event(), asyncio.Event()

        class Slow(Opus):
            async def stream(self, *args: Any, **kwargs: Any):
                if len(self.asked) == 1:
                    reached.set()
                    await gate.wait()  # at work on its second step, while more is asked
                async for event in super().stream(*args, **kwargs):
                    yield event

        fake = Slow(
            Reply(
                [],
                stop="tool_use",
                content=[
                    call("write_page_file", name="definition.json", content=json.dumps({**TANK, "ops": {}})),
                    call("write_page_file", name="index.html", content=INDEX),
                    call("write_page_file", name="scene.js", content="draw(1)"),
                    call("write_page_file", name="../scene.js", content="x"),
                    call("write_page_file", name="notes.md", content="# タコの水槽\nscene.js が描く"),
                ],
            ),
            Reply([], stop="tool_use", content=[call("show_page")]),
            Reply(
                [],
                stop="tool_use",
                content=[
                    call("read_page_file", name="scene.js"),
                    call("read_page_file", name="nothing.js"),
                    call("edit_page_file", name="scene.js", old="draw", new="paint"),
                    call("edit_page_file", name="scene.js", old="x", new="y"),
                    call("write_page_file", name="definition.json", content=json.dumps(TANK)),
                ],
            ),
            Reply([], stop="tool_use", content=[call("show_page")]),
            Reply(["水槽のタコにした。貝も置いた。"]),
            Reply(["岩を大きくした。"]),
        )
        monkeypatch.setattr(expert, "_model", lambda most=0, patience=None: fake)
        talk.heard("タコにしてほしいな")
        # Asked by the voice, through its tool: begun, and the voice goes on.
        answer = await talk.used(voice.ASK_BUILDER, json.dumps({"request": "水槽に住むタコにして"}))
        assert answer and "数分かかる" in answer["result"] and talk.writer.busy
        assert (await talk.used(voice.ASK_BUILDER, {"request": " "}))["result"] == "何を頼むのかが書かれていない。"  # type: ignore[index]
        await asyncio.wait_for(reached.wait(), 5)
        # Asked for more while it works (by the expert, as it happens): the same work takes it in at its next step.
        assert "追加で伝えた" in talk.writer.ask("貝も置いて")
        gate.set()
        assert talk.writer.work
        await asyncio.wait_for(talk.writer.work, 5)
        first = fake.asked[0]
        assert first["tools"] == ["read_page_file", "write_page_file", "edit_page_file", "reset_page", "show_page"]
        assert "## definition.json" in first["system"] and "notes.md" in first["system"] and "{three}" not in first["system"]
        begun = first["messages"][0]["content"][0]["text"]
        assert "The conversation, its last turns:\nperson: タコにしてほしいな" in begun
        assert "- 水槽に住むタコにして" in begun and "Shown now: 小さな部屋" in begun
        # The draft began as the page the app comes with, its notes with it.
        assert "The draft's files: creature.js, definition.json, index.html, notes.md, plan.js, room.js" in begun
        assert "notes.md:\n# The small room" in begun
        wrote = [result["content"][0]["text"] for result in results(fake.asked[1])]
        assert wrote[2] == "Written. The files there are: creature.js, definition.json, index.html, notes.md, plan.js, room.js, scene.js" and wrote[
            3
        ].startswith("Not written: ../scene.js")
        meanwhile = fake.asked[2]["messages"][-1]["content"][-1]["text"]
        assert meanwhile.startswith("<asked-meanwhile>\n- 貝も置いて\n\nThe conversation, its last turns:\nperson: タコにしてほしいな") and meanwhile.endswith(
            "</asked-meanwhile>"
        )
        (refused,) = [block["toolResult"] for block in fake.asked[2]["messages"][-1]["content"] if "toolResult" in block]
        assert refused["content"][0]["text"].startswith("Not shown: definition.json: ops: 1 to 8")
        read, missing, edited, unedited, _ = (result["content"][0]["text"] for result in results(fake.asked[3]))
        assert read == "draw(1)" and missing.startswith("Not read: nothing.js") and edited == "Changed." and "0 times" in unedited
        (shown,) = results(fake.asked[4])
        assert shown["content"][0]["text"].startswith("Shown")
        states = [message for message in sent if message["type"] == "stage.events"]
        assert len(states) == 1 and states[0]["page"] == {"url": f"http://127.0.0.1:9/{talk.draft.home.name}/2/index.html", "name": "タコの水槽"}
        assert (talk.draft.home / "2" / "scene.js").read_text() == "paint(1)"
        assert not (talk.draft.home / "2" / "notes.md").exists() and talk.draft.read("notes.md").startswith("# タコの水槽")  # the draft's alone
        assert reshaped == ["タコの水槽"] and talk.named == {}  # whoever has the voice is told, and what it named of the old page is over
        assert reported == ["水槽のタコにした。貝も置いた。"] and not talk.writer.busy
        # Asked again later, it goes on as the one that wrote it: told what is asked, and nothing it knows already.
        assert "数分かかる" in talk.writer.ask("岩を大きくして")
        await asyncio.wait_for(talk.writer.work, 5)
        assert (
            fake.asked[5]["messages"][-1]["content"][0]["text"].startswith("Asked:\n- 岩を大きくして\n\nThe conversation")
            and "Shown now" not in fake.asked[5]["messages"][-1]["content"][0]["text"]
            and len(fake.asked[5]["messages"]) > 9
        )
        assert reported[-1] == "岩を大きくした。"
        await talk.close()

    asyncio.run(go())


def test_the_expert_hands_a_page_to_whoever_writes_it_and_has_no_way_without(tmp_path, monkeypatch):
    talk, _ = talk_with(tmp_path)
    asked: list[object] = []
    assert talk.writer

    def ask(text: object) -> str:
        asked.append(text)
        return "頼んだ。"

    monkeypatch.setattr(talk.writer, "ask", ask)
    said, fake = answered(talk, monkeypatch, Reply([], stop="tool_use", content=[call("ask_builder", request="温泉のペンギンにして")]), Reply(["頼んだよ。"]))
    assert said == ["頼んだよ。"] and asked == ["温泉のペンギンにして"]
    assert fake.asked[0]["tools"] == ["write_chat", "ask_builder"] and "ask_builder" in fake.asked[0]["system"]
    (result,) = results(fake.asked[1])
    assert result["content"][0]["text"] == "頼んだ。"


def test_the_voice_begins_again_for_a_new_page_once_nothing_is_going_on_or_is_told_where_it_cannot():
    from duplex_voice.room.session import Session

    async def go(can: bool) -> list[str]:
        did: list[str] = []
        tank = pages.Page("http://pages.test:1/x/1/index.html", pages.definition(TANK))

        class Engine:
            busy = hearing = False

            async def renew(self) -> None:
                if not can:
                    raise Unsupported("no")
                did.append("renewed")

            async def tell(self, text: str) -> None:
                did.append(text)

        class Stub:
            engine = Engine()
            talk = type("T", (), {"waiting": 1, "body": type("B", (), {"page": tank})()})()

            def playing(self, margin: float = 0.0) -> bool:
                return False

        stub = Stub()
        work = asyncio.ensure_future(Session.reshape(stub))  # type: ignore[arg-type]
        await asyncio.sleep(0.25)
        assert not did  # the expert is being asked something: its answer is given first
        stub.talk.waiting = 0
        await asyncio.wait_for(work, 2)
        return did

    assert asyncio.run(go(True)) == ["renewed"]
    assert asyncio.run(go(False)) == ["あなたの体と、いる場所が変わった。あなたは水槽に住むタコ。泳ぐ、岩かげに隠れることができる。"]


def test_a_request_the_voice_passes_on_is_marked_on_the_turn_it_was_asked_in_and_one_with_nothing_in_it_is_not(tmp_path):
    from duplex_voice.nova.sonic import Sonic

    async def go() -> None:
        talk, _ = talk_with(tmp_path)
        assert talk.writer
        talk.writer._work = lambda: asyncio.sleep(0)  # type: ignore[method-assign]
        turns = [
            {"role": "user", "id": 1, "text": "こんにちは"},
            {"role": "assistant", "id": 2, "text": "やあ"},
            {"role": "user", "id": 3, "text": "壁を水色にして"},
        ]
        given: list[dict] = []

        class Stub:
            def __init__(self) -> None:
                self.watching = {"turn": 0}

            log = type("Log", (), {"last_user": lambda self: turns[2]})()
            on = type("On", (), {"called": staticmethod(talk.used)})()

            async def give(self, link: Any, use: str, found: dict) -> None:
                given.append(found)

        stub = Stub()
        await Sonic.tool_used(stub, None, {"toolName": voice.ASK_BUILDER, "toolUseId": "t1", "content": json.dumps({"request": " "})})  # type: ignore[arg-type]
        assert given[-1] == {"result": "何を頼むのかが書かれていない。"} and stub.watching["turn"] == 0 and "built" not in turns[2]
        await Sonic.tool_used(stub, None, {"toolName": voice.ASK_BUILDER, "toolUseId": "t2", "content": json.dumps({"request": "壁を水色に"})})  # type: ignore[arg-type]
        assert "数分かかる" in given[-1]["result"] and stub.watching["turn"] == 3
        assert [turn.get("built") for turn in turns] == [None, None, True]
        await talk.close()

    asyncio.run(go())


def test_the_watcher_takes_up_a_request_for_the_page_the_voice_said_it_passed_on_and_did_not(monkeypatch):
    from duplex_voice import llm
    from duplex_voice.nova import prompts, watcher

    given: list[dict] = []
    reports: list[dict] = []

    class Messages:
        async def create(self, **asked: Any) -> Any:
            given.append(asked)
            report = type("Block", (), {"type": "tool_use", "input": reports.pop(0)})()
            return type("Response", (), {"content": [report]})()

    monkeypatch.setattr(llm, "client", lambda: type("Client", (), {"messages": Messages()})())
    turns = [{"role": "user", "text": "床にクッションを置いて"}, {"role": "assistant", "text": "あわせてお願いしておくね"}]
    reports += [{"kind": "C", "question": "床にクッションを置いて"}]
    # Taken up, the voice having said in so many words that it passed the request on.
    assert asyncio.run(watcher.unasked(turns)) == ("C", "床にクッションを置いて")
    told = given[0]["system"]
    assert told == prompts.WATCH and "次の A、B、C のどれかに" in told and "C のときは" in told
    assert told.index("B. 取りこぼし") < told.index("C. 作る係に頼んでいない") < told.index("A のときは")
    assert given[0]["tools"][0]["input_schema"]["properties"]["kind"]["enum"] == ["none", "A", "B", "C"]
    assert given[0]["messages"][0]["content"].endswith("user の最後の発言を、体と場所を作る係に頼んだか: いいえ")
    assert "作る係に頼むべきなのに" in given[0]["tools"][0]["description"]
    # Not where the voice did not say so, nor where the last words are the user's; a request of a word or two is one.
    reports += [{"kind": "C", "question": "床にクッションを置いて"}] * 2 + [{"kind": "C", "question": "猫に"}, {"kind": "A", "question": "猫に"}]
    said = [{"role": "user", "text": "床にクッションを置いて"}, {"role": "assistant", "text": "クッションいいね"}]
    assert asyncio.run(watcher.unasked(said)) == ("", "")
    assert asyncio.run(watcher.unasked([*turns, {"role": "user", "text": "お願いね"}])) == ("", "")
    short = [{"role": "user", "text": "猫にして"}, {"role": "assistant", "text": "頼んでおくね 待ってて"}]
    assert asyncio.run(watcher.unasked(short)) == ("C", "猫に")
    assert asyncio.run(watcher.unasked(short)) == ("", "")  # (a question for the expert is longer)


class Bucket:
    """Stands in for S3's client: the objects it holds, each with the type it was put with."""

    def __init__(self) -> None:
        self.held: dict[str, tuple[bytes, str]] = {}
        self.puts = 0

    def _missing(self, code: str = "NoSuchKey"):
        from botocore.exceptions import ClientError

        return ClientError({"Error": {"Code": code}}, "S3")

    def put_object(self, Bucket, Key, Body, ContentType="", CacheControl="", IfNoneMatch=None):
        if IfNoneMatch == "*" and Key in self.held:
            raise self._missing("PreconditionFailed")
        self.held[Key], self.puts = (Body, ContentType), self.puts + 1

    def get_object(self, Bucket, Key):
        import io

        if Key not in self.held:
            raise self._missing()
        return {"Body": io.BytesIO(self.held[Key][0])}

    def head_object(self, Bucket, Key):
        import hashlib

        if Key not in self.held:
            raise self._missing("404")
        return {"ETag": f'"{hashlib.md5(self.held[Key][0], usedforsecurity=False).hexdigest()}"'}

    def copy_object(self, Bucket, Key, CopySource):
        self.held[Key] = self.held[CopySource["Key"]]

    def delete_object(self, Bucket, Key):
        self.held.pop(Key, None)

    def get_paginator(self, name):
        held = self.held

        class Pages:
            def paginate(self, Bucket, Prefix, Delimiter=""):
                under = sorted(key for key in held if key.startswith(Prefix))
                if not Delimiter:
                    return [{"Contents": [{"Key": key} for key in under[:2]]}, {"Contents": [{"Key": key} for key in under[2:]]}]
                return [
                    {
                        "CommonPrefixes": [
                            {"Prefix": one}
                            for one in sorted({Prefix + key.removeprefix(Prefix).split("/")[0] + "/" for key in under if "/" in key.removeprefix(Prefix)})
                        ]
                    }
                ]

        return Pages()


def test_a_draft_in_a_bucket_is_written_shown_and_put_back_as_one_in_a_directory_is():
    bucket = Bucket()
    shelf = pages.S3Shelf("s3://a-bucket/pages/", "https://pages.test/", client=bucket)
    draft = shelf.draft("room1")
    assert isinstance(draft, pages.S3Draft) and draft.names() == []
    draft.begin()
    home = shelf.of("room1")
    assert home == pages.S3Shelf("s3://a-bucket/pages", "https://pages.test", client=bucket).of("room1")  # (the key is the bucket's)
    assert home != shelf.of("room2") and "room1" not in home
    assert draft.names() == ["creature.js", "definition.json", "index.html", "notes.md", "plan.js", "room.js"]
    assert bucket.held[f"pages/drafts/{home}/index.html"][1] == "text/html; charset=utf-8"
    assert bucket.held[f"pages/drafts/{home}/notes.md"][1] == "text/markdown; charset=utf-8"
    with pytest.raises(pages.Unfit, match="no such file"):
        draft.read("scene.js")
    with pytest.raises(pages.Unfit, match="a file's name"):
        draft.write("../key", "x")
    page = draft.show()
    assert page.url == f"https://pages.test/{home}/1/index.html" and page.definition == room().definition
    shown = sorted(key.removeprefix(f"pages/shown/{home}/") for key in bucket.held if key.startswith("pages/shown/"))
    assert [name for name in shown if name.startswith("1/")] == ["1/creature.js", "1/definition.json", "1/index.html", "1/plan.js", "1/room.js"]
    assert "stage.js" in shown and bucket.held[f"pages/shown/{home}/stage.js"][0] == (pages.HERE / "stage.js").read_bytes()
    # What was shown stays as it was; what any page loads is not sent again while it is the same.
    draft.write("plan.js", "const PLAN = {};")
    draft.write("extra.js", "x")
    draft.begin()
    assert draft.read("plan.js") == "const PLAN = {};"
    puts = bucket.puts
    assert draft.show().url.endswith("/2/index.html") and bucket.puts == puts
    assert bucket.held[f"pages/shown/{home}/1/plan.js"][0] == (pages.START / "plan.js").read_bytes()
    assert bucket.held[f"pages/shown/{home}/2/plan.js"][0] == b"const PLAN = {};"
    draft.reset()
    assert draft.names() == ["creature.js", "definition.json", "index.html", "notes.md", "plan.js", "room.js"]
    assert draft.read("plan.js") == (pages.START / "plan.js").read_text() and f"pages/shown/{home}/2/extra.js" in bucket.held
    with pytest.raises(ValueError, match="bucket"):
        pages.S3Shelf("s3://Not_A_Bucket", "https://pages.test")
    with pytest.raises(ValueError, match="prefix"):
        pages.S3Shelf("s3://a-bucket/a/../b", "https://pages.test")


def test_what_gives_the_bucket_out_answers_with_the_headers_this_server_gives_a_page():
    from pathlib import Path

    site = (Path(__file__).parent.parent / "deploy" / "terraform" / "site.tf").read_text()
    assert f'"{pages.POLICY}"' in site


def test_a_bucket_of_pages_is_given_out_at_an_origin_that_is_named_whole():
    from duplex_voice import server

    def parsed(*more: str):
        return server.arguments(["--sonic", "--pages", "s3://a-bucket/pages", *more])

    assert parsed("--pages-origin", "https://pages.example.com/", "--runtime").pages_origin == "https://pages.example.com"
    for wrong in (
        "http://pages.example.com",
        "https://user@pages.example.com",
        "https://pages.example.com:abc",
        "https://pages.example.com/x",
        "https://pages example.com",
    ):
        with pytest.raises(SystemExit):
            parsed("--pages-origin", wrong)
    with pytest.raises(SystemExit):
        parsed()
    # A Runtime's are in a bucket: a browser cannot reach another port of it.
    for directory in ([], ["--pages", "/tmp/pages"]):
        with pytest.raises(SystemExit):
            server.arguments(["--sonic", "--runtime", *directory])
    # Kept in a directory unless said, and given out at the server's next port; whatever the engine.
    assert (server.arguments([]).pages, server.arguments(["--port", "9000"]).pages_origin) == ("pages", "http://127.0.0.1:9001")


def test_the_page_is_given_out_saying_what_it_may_reach_besides_where_it_came_from():
    from duplex_voice import server

    # Its frame holds what it is told and nothing else: not what is at the page's own origin.
    assert server.policy(["https://pages.test"], ["https://b.s3.test"], ["https://b.s3.test"]) == (
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https://b.s3.test; "
        "connect-src 'self' https://b.s3.test; frame-src https://pages.test; worker-src 'none'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    )
    assert "; img-src 'self'; connect-src 'self'; frame-src 'none'; " in server.policy([], [], [])
    # What gives the page out at the site says the same, with what Terraform knows in the places of the origins.
    site = (Path(__file__).parent.parent / "deploy" / "terraform" / "site.tf").read_text()
    said = re.search(r'content_security_policy = join\("; ", \[\n(.*?)\n\s*\]\)', site, re.S)
    assert said
    bucket, sign_in = "${local.files_origin}", "https://${local.auth_host}"
    agentcore = "bedrock-agentcore.${var.region}.amazonaws.com"
    reach = ["https://cognito-idp.${var.region}.amazonaws.com", f"https://{agentcore}", f"wss://{agentcore}", bucket, sign_in]
    assert [line.strip().strip(",").strip('"') for line in said.group(1).splitlines()] == (
        server.policy(["https://${local.sites.inner.host}", sign_in], reach, [bucket]).split("; ")
    )


@pytest.mark.filterwarnings("ignore::aiohttp.web.NotAppKeyWarning")
def test_all_the_server_answers_is_sent_with_the_policy_by_whatever_address_the_page_is_asked_for(tmp_path):
    from aiohttp.test_utils import TestClient, TestServer

    from duplex_voice import server

    async def go() -> None:
        app = server.application(server.arguments(["--pages", str(tmp_path), "--pages-origin", "http://127.0.0.1:9"]))
        app.on_startup.clear()
        app.on_cleanup.clear()
        async with TestClient(TestServer(app)) as client:
            for path in ("/", "/index.html", "/index.html/", "/worklets.js", "/nothing"):
                response = await client.get(path)
                assert response.headers["Content-Security-Policy"] == server.policy(["http://127.0.0.1:9"], [], []), path

    if (server.WEB / "index.html").is_file():
        asyncio.run(go())


def test_a_conversation_begins_with_a_copy_of_the_apps_page_at_the_shelf_or_with_what_it_last_showed(tmp_path):
    talk, _ = talk_with(tmp_path)
    assert talk.draft
    home = talk.draft.home
    assert talk.body.page.url == f"http://127.0.0.1:9/{home.name}/1/index.html" and talk.body.definition == room().definition
    assert (home / "1" / "room.js").read_text() == (pages.START / "room.js").read_text() and not (home / "1" / "notes.md").exists()
    # The same room again (the server started anew): what it last showed, and no new copy while that can be read.
    talk.draft.write("definition.json", json.dumps(TANK))
    talk.draft.write("index.html", INDEX)
    talk.draft.show()
    again, _ = talk_with(tmp_path)
    assert again.body.page.url.endswith(f"/{home.name}/2/index.html") and again.body.definition.name == "タコの水槽"
    assert sorted(path.name for path in home.iterdir()) == ["1", "2", "draft"]
    # A copy that is not whole (its definition is written last), or that cannot be read as a page any more, is
    # passed over for the one before; and with none left, the app's own is shown as a new copy. The draft is left as
    # it is, and is not shown by this.
    (home / "2" / "definition.json").unlink()
    assert talk_with(tmp_path)[0].body.page.url.endswith("/1/index.html")
    (home / "1" / "definition.json").write_text("{}")
    last, _ = talk_with(tmp_path)
    assert last.body.page.url.endswith("/3/index.html") and last.body.definition == room().definition
    assert (home / "3" / "index.html").read_text() == (pages.START / "index.html").read_text() and not (home / "3" / "notes.md").exists()
    assert json.loads((home / "draft" / "definition.json").read_text())["name"] == "タコの水槽"
    # In a bucket, the same.
    bucket = Bucket()
    draft = pages.S3Shelf("s3://a-bucket/pages", "https://pages.test", client=bucket).draft("room1")
    first = draft.opening()
    assert first.url.endswith("/1/index.html") and draft.opening().url == first.url
    draft.write("definition.json", json.dumps(TANK))
    draft.show()
    assert draft.opening().url.endswith("/2/index.html") and draft.opening().definition.name == "タコの水槽"
