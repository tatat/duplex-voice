"""The files of a conversation: kept in a directory and given out by the server, attached by a page, read and made
by the expert, and run through scripts."""

import asyncio
import io
import json
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from botocore.exceptions import ClientError
from conftest import RUNTIME, shelf
from test_expert import Opus, Reply, results

from duplex_voice import expert, files, sandbox
from duplex_voice.talk import Talk


def talk_with(tmp_path, box: Any = None) -> tuple[Talk, list[dict]]:
    sent: list[dict] = []

    async def send(event: dict) -> None:
        sent.append(event)

    return Talk(send, shelf(), store=files.Local(tmp_path), room="room1", sandbox=box), sent


def test_a_file_a_page_offers_is_sent_through_the_door_it_is_given_and_is_then_in_the_conversation(tmp_path):
    async def scenario():
        talk, sent = talk_with(tmp_path)
        assert talk.files
        app = web.Application()
        app.add_routes(talk.files.store.routes())  # type: ignore[attr-defined]
        async with TestClient(TestServer(app)) as client:
            door = await talk.files.offer("../../etc/data.csv", "text/csv", 5, "たろう")
            assert door["url"] == f"files/room1/{door['id']}" and door["fields"] == {}
            assert await talk.files.sent(door["id"]) is None and door["id"] in talk.files.offered  # said before it was sent: still expected
            form = aiohttp.FormData()
            form.add_field("file", b"a,b\n1", filename="x")
            assert (await client.post(f"/{door['url']}", data=form)).status == 204
            file = await talk.files.sent(door["id"])
            assert file and (file.name, file.type, file.size, file.by) == ("data.csv", "text/csv", 5, "たろう")
            assert sent[-1] == {"type": "attachment", "file": {**talk.files.shown(file), "url": door["url"]}}
            assert await talk.files.sent(door["id"]) is None  # once
            # A form of no known length is not read.
            unsized = await talk.files.offer("x.txt", "text/plain", 1, "たろう")

            async def body():
                yield b"--x\r\n"

            assert (await client.post(f"/{unsized['url']}", data=body(), headers={"Content-Type": "multipart/form-data; boundary=x"})).status == 411
            # The door is for that file alone, and once.
            again = aiohttp.FormData()
            again.add_field("file", b"other", filename="x")
            assert (await client.post(f"/{door['url']}", data=again)).status == 403
            assert (await client.post("/files/room1/0123456789abcdef", data=again)).status == 403
            # Given out as a file to keep, whatever it says it is: only a picture is shown in the page.
            got = await client.get(f"/{door['url']}")
            assert await got.read() == b"a,b\n1" and got.headers["Content-Type"] == "application/octet-stream"
            assert got.headers["Content-Disposition"].startswith("attachment") and got.headers["X-Content-Type-Options"] == "nosniff"
            picture = await talk.files.add("plot.png", b"\x89PNG", "image/png")
            shown = await client.get(f"/{talk.files.shown(picture)['url']}")
            assert shown.headers["Content-Type"] == "image/png" and shown.headers["Content-Disposition"].startswith("inline")
            assert (await client.get("/files/room1/ffffffffffffffff")).status == 404
            assert (await client.get("/files/room1/..%2F..%2Fx")).status == 404

    asyncio.run(scenario())


def test_a_file_too_large_or_one_too_many_is_refused(tmp_path, monkeypatch):
    async def scenario():
        talk, _ = talk_with(tmp_path)
        assert talk.files
        for size in (0, files.SIZE + 1, "5", True, None):
            with pytest.raises(files.Refused):
                await talk.files.offer("a.txt", "text/plain", size, "たろう")
        monkeypatch.setattr(files, "MOST", 2)
        await talk.files.add("a.txt", b"a")
        held = await talk.files.offer("b.txt", "text/plain", 1, "たろう")  # offered, not yet sent: counted
        with pytest.raises(files.Refused):
            await talk.files.add("c.txt", b"c")
        # An offer nothing came of runs out: its place is free, and its door is shut.
        talk.files.offered[held["id"]] = (*talk.files.offered[held["id"]][:3], 0.0)  # (as if OFFER had gone by)
        late = await talk.files.offer("d.txt", "text/plain", 1, "たろう")
        store = talk.files.store
        assert isinstance(store, files.Local) and f"room1/{held['id']}" not in store.expected and held["id"] not in talk.files.offered
        await talk.close()  # and when the conversation ends, so is every door still open
        assert not store.expected and not talk.files.offered and late["id"] not in talk.files.kept
        monkeypatch.setattr(files, "MOST", 10)
        # More than was offered does not get through the door.
        monkeypatch.setattr(files, "SIZE", 4)
        app = web.Application()
        app.add_routes(talk.files.store.routes())  # type: ignore[attr-defined]
        async with TestClient(TestServer(app)) as client:
            talk.files.kept.clear()
            door = await talk.files.offer("big.bin", "", 4, "たろう")
            form = aiohttp.FormData()
            form.add_field("file", b"12345", filename="x")
            assert (await client.post(f"/{door['url']}", data=form)).status == 413
            assert await talk.files.sent(door["id"]) is None
            # Nor does a form with anything before the file, or one longer than a file may be.
            door = await talk.files.offer("big.bin", "", 4, "たろう")
            form = aiohttp.FormData()
            form.add_field("other", "x" * 10)
            form.add_field("file", b"1234", filename="x")
            assert (await client.post(f"/{door['url']}", data=form)).status == 400
            monkeypatch.setattr(files, "SLACK", 0)
            door = await talk.files.offer("big.bin", "", 4, "たろう")
            form = aiohttp.FormData()
            form.add_field("file", b"1234", filename="x")
            assert (await client.post(f"/{door['url']}", data=form)).status == 413

    asyncio.run(scenario())


def test_what_is_written_and_attached_is_kept_where_it_happened_and_told_with_the_turn_before(tmp_path):
    async def scenario():
        talk, sent = talk_with(tmp_path)
        assert talk.files
        first = talk.heard("これを見て")
        file = await talk.files.add("data.csv", b"a,b", by="たろう")
        talk.saying("見たよ。")
        await talk.wrote("| a | b |\n|---|---|")
        assert sent[-1] == {"type": "chat.note", "text": "| a | b |\n|---|---|"}
        talk.saying("ほかには？")  # said after something was written: another turn, after it
        script = talk.script()
        assert [row["role"] for row in script] == ["user", "assistant", "assistant"]
        assert f'event: たろう attached a file to the chat: "data.csv" (id {file.id}, text/csv, 3 bytes)' in script[0]["text"]
        assert "event: the expert wrote in the chat (shown to the user, not spoken):\n| a | b |" in script[1]["text"]
        # A page that comes in is shown them in the order they came.
        shown = talk.shown()
        assert [next(iter(row)) for row in shown] == ["role", "file", "role", "note", "role"]
        assert shown[1]["file"]["name"] == "data.csv" and shown[3] == {"note": "| a | b |\n|---|---|"}
        later = talk.heard("ありがとう")
        assert talk.shown(later) == [later] and talk.shown(first)[0] is first

    asyncio.run(scenario())


def answered(talk: Talk, monkeypatch, *replies: Reply) -> tuple[list[str], Opus]:
    fake = Opus(*replies)
    monkeypatch.setattr(expert, "_model", lambda: fake)

    async def all_of_it():
        return [part async for part in talk.think("頼み", turns=[{"role": "user", "text": "頼み"}])]

    return asyncio.run(all_of_it()), fake


def call(tool: str, **given: Any) -> tuple[str, dict, str]:
    return (f"use-{tool}", given, tool)


def test_the_expert_writes_in_the_chat_and_reads_and_attaches_files(tmp_path, monkeypatch):
    talk, sent = talk_with(tmp_path)
    assert talk.files
    file = asyncio.run(talk.files.add("notes.txt", "要点は三つ".encode(), by="たろう"))
    said, fake = answered(
        talk,
        monkeypatch,
        Reply([], stop="tool_use", content=[call("read_file", id=file.id), call("read_file", id="nothing")]),
        Reply([], stop="tool_use", content=[call("write_chat", markdown="- 一\n- 二"), call("attach_file", name="summary.md", text="# 要約")]),
        Reply(["チャットにまとめた。"]),
    )
    assert said == ["チャットにまとめた。"]
    assert fake.asked[0]["tools"] == ["write_chat", "read_file", "attach_file", "ask_builder"]  # no scripts unless there is somewhere to run them
    assert "チャット:" in fake.asked[0]["system"] and "ファイル:" in fake.asked[0]["system"] and "run_script" not in fake.asked[0]["system"]
    read, missing = results(fake.asked[1])
    assert read["content"] == [{"text": "要点は三つ"}] and "そのファイルはない" in missing["content"][0]["text"]
    assert {"type": "chat.note", "text": "- 一\n- 二"} in sent
    made = sent[-1]["file"]
    assert (made["name"], made["mime"], made["by"]) == ("summary.md", "text/markdown", "")
    assert asyncio.run(talk.files.read(made["id"]))[1] == "# 要約".encode()


def test_a_picture_is_read_as_a_picture(tmp_path, monkeypatch):
    talk, _ = talk_with(tmp_path)
    assert talk.files
    file = asyncio.run(talk.files.add("photo.png", b"\x89PNG\r\n", "image/png", by="たろう"))
    _, fake = answered(talk, monkeypatch, Reply([], stop="tool_use", content=[call("read_file", id=file.id)]), Reply(["写真だった。"]))
    assert results(fake.asked[1])[0]["content"][0]["image"]["format"] == "png"


class Interpreter:
    """Stands in for AgentCore's code interpreter: keeps the files it is given, and runs nothing: ``ran`` is what each
    script is taken to have printed and written (in its own directory, or at a path under out/). ``lost``: the
    script, counted from 1, before which the session is ended."""

    def __init__(self, *ran: tuple[str, dict[str, bytes]], lost: int = 0) -> None:
        self.ran, self.sessions, self.lost = list(ran), 0, lost
        self.files: dict[str, bytes] = {}  # what is under out/
        self.into = ""  # the directory the script being run was given
        self.kept: dict[str, bytes] = {}  # what it was given
        self.calls: list[tuple[str, str]] = []

    def start_code_interpreter_session(self, **asked: Any) -> dict:
        self.sessions += 1
        self.files, self.kept, self.into = {}, {}, ""  # a session of its own: nothing of the one before
        return {"sessionId": f"s{self.sessions}"}

    def stop_code_interpreter_session(self, **asked: Any) -> dict:
        self.calls.append(("stop", asked["sessionId"]))
        return {}

    def invoke_code_interpreter(self, *, name: str, arguments: dict, sessionId: str, **asked: Any) -> dict:
        self.calls.append((name, sessionId))
        result: dict = {"content": []}
        if name == "writeFiles":
            self.kept |= {one["path"]: one["blob"] for one in arguments["content"]}
        elif name == "executeCode" and arguments["code"] == sandbox._LEFT:
            listed = {path: len(data) for path, data in self.files.items()}
            result["structuredContent"] = {"stdout": json.dumps(listed) + "\n"}
        elif name == "executeCode" and arguments["code"].startswith("import os, shutil; OUT = "):
            self.into = arguments["code"].split("'")[1]
            self.files = {path: data for path, data in self.files.items() if not path.startswith(f"{self.into}/")}
        elif name == "executeCode":
            self.lost -= 1
            if self.lost == 0:
                raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "the session has ended"}}, "InvokeCodeInterpreter")
            printed, left = self.ran.pop(0)
            self.files |= {path if path.startswith("out/") else f"{self.into}/{path}": data for path, data in left.items()}
            result["structuredContent"] = {"stdout": printed, "stderr": "", "exitCode": 0}
        elif name == "readFiles":
            result["content"] = [
                {"type": "resource", "resource": {"type": "blob", "uri": f"file:///{path}", "blob": self.files[path]}} for path in arguments["paths"]
            ]
        return {"stream": [{"result": result}]}


def test_a_script_is_given_the_files_named_and_what_it_leaves_is_attached_when_the_expert_says_so(tmp_path, monkeypatch):
    aws = Interpreter(("合計 3\n", {"plot.png": b"\x89PNG", "sub/table.csv": b"x,y"}), ("もう一度\n", {"plot.png": b"\x89PN2"}), lost=2)
    box = sandbox.Sandbox(lambda: aws)
    talk, sent = talk_with(tmp_path, box)
    assert talk.files
    file = asyncio.run(talk.files.add("data.csv", b"a\n1\n2", by="たろう"))
    other = asyncio.run(talk.files.add("data.csv", b"b", by="はなこ"))  # of the same name: given under another
    said, fake = answered(
        talk,
        monkeypatch,
        Reply([], stop="tool_use", content=[call("run_script", code="print(1 + 2)", files=[file.id, other.id, file.id])]),
        Reply([], stop="tool_use", content=[call("run_script", code="print('again')", files=[file.id])]),
        Reply(
            [],
            stop="tool_use",
            content=[
                call("attach_file", name="グラフ.png", path="out/2/plot.png"),
                call("attach_file", name="表.csv", path="out/1/sub/table.csv"),  # of the script before: gone with its session
                call("attach_file", name="nothing.png", path="out/2/nothing.png"),
                call("attach_file", name="passwd", path="/etc/passwd"),
                call("attach_file", name="both.txt", path="out/2/plot.png", text="x"),
            ],
        ),
        Reply(["合計は3。"]),
    )
    assert said == ["合計は3。"] and fake.asked[0]["tools"][-2] == "run_script" and "run_script" in fake.asked[0]["system"]
    # The session was gone when the second script was to run: begun again, once, and given its files again.
    assert aws.sessions == 2 and aws.kept == {"in/data.csv": b"a\n1\n2"}
    assert [session for name, session in aws.calls if name == "writeFiles"] == ["s1", "s1", "s2"]
    first = results(fake.asked[1])[0]["content"][0]["text"]
    assert "標準出力:\n合計 3" in first and "out/1/plot.png（4 バイト）" in first and "out/1/sub/table.csv" in first
    second = results(fake.asked[2])[0]["content"][0]["text"]
    assert "out/2/plot.png（4 バイト）" in second and "out/1" not in second  # its own directory, numbered on
    # Nothing is attached by a script: only what the expert names, and only from under out/.
    attached = [event["file"] for event in sent if event["type"] == "attachment"][2:]
    assert [(one["name"], one["mime"]) for one in attached] == [("グラフ.png", "image/png")]
    assert asyncio.run(talk.files.read(attached[0]["id"]))[1] == b"\x89PN2"
    told = sorted(result["content"][0]["text"] for result in results(fake.asked[3]))
    assert [one[:6] for one in told] == ["text か", "添付した: ", "添付できなか", "添付できなか", "添付できなか"]
    assert [name for name, _ in aws.calls].count("readFiles") == 1
    asyncio.run(box.close())
    assert aws.calls[-1] == ("stop", "s2")


def test_a_script_that_cannot_be_run_is_told_to_the_expert_and_scripts_are_counted(tmp_path, monkeypatch):
    class Down:
        def start_code_interpreter_session(self, **asked: Any) -> dict:
            raise RuntimeError("AccessDeniedException")

    talk, _ = talk_with(tmp_path, sandbox.Sandbox(lambda: Down()))
    monkeypatch.setattr(sandbox, "RUNS", 1)
    _, fake = answered(
        talk,
        monkeypatch,
        Reply([], stop="tool_use", content=[call("run_script", code="1"), call("run_script", code="2")]),
        Reply(["できなかった。"]),
    )
    one, two = sorted(result["content"][0]["text"] for result in results(fake.asked[1]))
    assert "スクリプトの実行はここまで" in one and "実行できなかった: AccessDeniedException" in two


def test_a_file_that_cannot_be_brought_back_is_said_so_and_no_session_is_begun_after_the_end(tmp_path):
    class Broken(Interpreter):
        def invoke_code_interpreter(self, *, name: str, arguments: dict, sessionId: str, **asked: Any) -> dict:
            if name == "readFiles":
                return {"stream": [{"result": {"isError": True, "content": [{"type": "text", "text": "no such file"}]}}]}
            return super().invoke_code_interpreter(name=name, arguments=arguments, sessionId=sessionId, **asked)

    async def scenario():
        # What a script wrote where a later one is to write is not taken for the later one's: its directory is new.
        aws = Broken(("一度\n", {"a.txt": b"a", "out/2/stale.txt": b"s"}), ("二度\n", {}))
        box = sandbox.Sandbox(lambda: aws)
        ran = await box.run("print('once')")
        assert ran["into"] == "out/1" and ran["left"] == [("out/1/a.txt", 1)] and aws.sessions == 1
        assert (await box.run("print('twice')"))["left"] == [] and "out/2/stale.txt" not in box.left
        with pytest.raises(sandbox.Failed, match="の下にない"):
            await box.fetch("out/2/stale.txt")
        with pytest.raises(sandbox.Failed, match="readFiles"):
            await box.fetch("out/1/a.txt")
        # What is listed and not given when asked for is said so.
        aws.invoke_code_interpreter = lambda **asked: (  # type: ignore[method-assign]
            {"stream": [{"result": {"content": []}}]} if asked["name"] == "readFiles" else Interpreter.invoke_code_interpreter(aws, **asked)
        )
        with pytest.raises(sandbox.Failed, match="取り出せなかった"):
            await box.fetch("out/1/a.txt")
        # A list that names anything not under out/ is not taken, and what was listed before is no longer read.
        for forged in ('{"in/data.csv": 1}', '{"out/../in/x": 1}', '{"/etc/passwd": 1}', '{"out/1/a.txt": "x"}', '{"out/1/a.txt": true}', "[]"):
            aws.ran.append(("", {}))
            aws.invoke_code_interpreter = lambda forged=forged, **asked: (  # type: ignore[method-assign]
                {"stream": [{"result": {"content": [], "structuredContent": {"stdout": forged}}}]}
                if asked["arguments"].get("code") == sandbox._LEFT
                else Interpreter.invoke_code_interpreter(aws, **asked)
            )
            with pytest.raises(sandbox.Failed, match="could not be listed"):
                await box.run("print('forged')")
            assert box.left == {}
            with pytest.raises(sandbox.Failed, match="の下にない"):
                await box.fetch("out/1/a.txt")
        await box.close()
        with pytest.raises(sandbox.Failed):  # nothing is asked of it any more
            await box.run("print('late')")
        assert aws.sessions == 1

    asyncio.run(scenario())


def test_the_watcher_reads_what_the_voice_said_around_something_written_as_one_answer(monkeypatch):
    from duplex_voice import llm
    from duplex_voice.nova import watcher

    # As the history keeps it: the voice answered the second question itself, the expert wrote in the chat, and the
    # voice then told the answer to the first.
    asked = [{"question": "売上を集計して"}]
    turns: list[dict] = [
        {"role": "user", "text": "売上を集計して"},
        {"role": "assistant", "text": "ちょっと考えるのだ"},
        {"role": "user", "text": "ところで好きな食べ物は何"},
        {"role": "assistant", "text": "ずんだもちが一番好きなのだ"},
        {"role": "assistant", "text": "合計は九百五だったのだ", "asked": asked},
    ]
    assert watcher.joined(turns)[1:] == [
        {"role": "assistant", "text": "ちょっと考えるのだ"},
        {"role": "user", "text": "ところで好きな食べ物は何"},
        {"role": "assistant", "text": "ずんだもちが一番好きなのだ 合計は九百五だったのだ", "asked": asked},
    ]
    assert "asked" not in turns[3]  # (the turns themselves are as they were)
    read: list[str] = []

    reports: list[dict] = []  # what the fast model is taken to report, in turn

    class Messages:
        async def create(self, **given: Any) -> Any:
            read.append(given["messages"][0]["content"])
            report = type("Block", (), {"type": "tool_use", "input": reports.pop(0)})() if reports else None
            return type("Response", (), {"content": [report] if report else []})()

    monkeypatch.setattr(llm, "client", lambda: type("Client", (), {"messages": Messages()})())
    assert asyncio.run(watcher.unasked(turns)) == ("", "")
    # What it reports is taken as before: a question let go by is; a promise is not, of an answer the expert was asked for.
    reports += [{"kind": "B", "question": "好きな食べ物を教えて"}, {"kind": "A", "question": "売上を、もう一度調べて"}]
    assert asyncio.run(watcher.unasked(turns)) == ("B", "好きな食べ物を教えて")
    assert asyncio.run(watcher.unasked(turns)) == ("", "")
    reports += [{"kind": "A", "question": "天気を、もう一度調べて"}]
    assert asyncio.run(watcher.unasked([{"role": "user", "text": "明日の天気は"}, {"role": "assistant", "text": "いま調べてるところなのだ"}])) == (
        "A",
        "天気を、もう一度調べて",
    )
    assert (
        "最後のやりとり:\nuser: ところで好きな食べ物は何\nassistant: ずんだもちが一番好きなのだ 合計は九百五だったのだ［裏の係に聞いた: 売上を集計して］\n"
        in read[0]
    )


class Bucket:
    """Stands in for S3's client: the objects it was given, and what was asked of it to sign."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}  # key -> (bytes, type)
        self.signed: list[dict] = []
        self.looked: Any = None  # called when an object has been looked at (head), before anything else is asked
        self.down = False

    def _found(self, key: str) -> tuple[bytes, str]:
        if key not in self.objects:
            raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
        return self.objects[key]

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> dict:
        self.objects[Key] = (Body, ContentType)
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        return {"Body": io.BytesIO(self._found(Key)[0])}

    def head_object(self, *, Bucket: str, Key: str) -> dict:
        if self.down:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "HeadObject")
        data, _ = self._found(Key)
        if self.looked:
            self.looked(Key)
        return {"ContentLength": len(data), "ETag": f'"{hash(data)}"'}

    def copy_object(self, *, Bucket: str, Key: str, CopySource: dict, CopySourceIfMatch: str) -> dict:
        data, type = self._found(CopySource["Key"])
        if CopySourceIfMatch != f'"{hash(data)}"':
            raise ClientError({"Error": {"Code": "PreconditionFailed", "Message": "changed"}}, "CopyObject")
        self.objects[Key] = (data, type)
        return {}

    def delete_object(self, *, Bucket: str, Key: str) -> dict:
        if self.down:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "DeleteObject")
        self.objects.pop(Key, None)
        return {}

    def generate_presigned_post(self, bucket: str, key: str, **asked: Any) -> dict:
        self.signed.append({"key": key, **asked})
        return {"url": f"https://{bucket}.s3.test/", "fields": {"key": key, **asked["Fields"], "policy": "p"}}

    def generate_presigned_url(self, operation: str, *, Params: dict, ExpiresIn: int) -> str:
        self.signed.append({"operation": operation, "expires": ExpiresIn, **Params})
        return f"https://{Params['Bucket']}.s3.test/{Params['Key']}?signed"


def test_in_a_bucket_a_page_sends_and_reads_at_addresses_signed_for_it():
    async def scenario():
        aws, sent = Bucket(), []

        async def send(event: dict) -> None:
            sent.append(event)

        store = files.S3.at("s3://a-bucket/some/where/")
        store._client = aws
        assert (store.bucket, store.prefix) == ("a-bucket", "some/where/")
        talk = Talk(send, shelf(), store=store, room="room1")
        assert talk.files
        # A page's file: an address to post it to, for that file alone.
        door = await talk.files.offer("表.csv", "text/csv", 3, "たろう")
        arrives = f"some/where/incoming/room1/{door['id']}"
        assert door["url"] == "https://a-bucket.s3.test/" and door["fields"]["key"] == arrives and door["fields"]["Content-Type"] == "text/csv"
        assert aws.signed[-1]["Conditions"] == [{"Content-Type": "text/csv"}, ["content-length-range", 1, files.SIZE]] and aws.signed[-1]["ExpiresIn"] == 120
        assert await talk.files.sent(door["id"]) is None and door["id"] in talk.files.offered  # said before it was sent
        aws.objects[arrives] = (b"a,b", "text/csv")
        file = await talk.files.sent(door["id"])
        kept = f"some/where/kept/room1/{door['id']}"
        assert file and file.size == 3 and list(aws.objects) == [kept]
        # Sent there again while the address lasts: nothing that is kept changes.
        aws.objects[arrives] = (b"other", "text/csv")
        assert await talk.files.sent(door["id"]) is None and (await talk.files.read(file.id))[1] == b"a,b"
        # Read at an address that says what it is shown as: a picture as one, anything else as a file to keep.
        assert sent[-1]["file"]["url"] == f"https://a-bucket.s3.test/{kept}?signed"
        assert aws.signed[-1]["ResponseContentType"] == "application/octet-stream" and aws.signed[-1]["ResponseContentDisposition"].startswith(
            "attachment; filename*=UTF-8''%E8%A1%A8.csv"
        )
        # Asked for again, since the address lasts an hour: signed anew, for a file of the conversation only.
        before = len(aws.signed)
        assert talk.files.link(file.id) == sent[-1]["file"]["url"] and len(aws.signed) == before + 1 and aws.signed[-1]["expires"] == 3600
        assert talk.files.link("0" * 16) is None and talk.files.link(None) is None and len(aws.signed) == before + 1
        picture = await talk.files.add("plot.png", b"\x89PNG", "image/png")
        assert aws.objects[f"some/where/kept/room1/{picture.id}"] == (b"\x89PNG", "image/png")
        assert aws.signed[-1]["ResponseContentType"] == "image/png" and aws.signed[-1]["ResponseContentDisposition"].startswith("inline")
        # Another sent to the same address after the first was looked at: neither is taken, and the offer stands.
        door = await talk.files.offer("二.txt", "text/plain", 1, "たろう")
        second = f"some/where/incoming/room1/{door['id']}"
        aws.objects[second] = (b"1", "text/plain")
        aws.looked = lambda key: aws.objects.__setitem__(key, (b"2", "text/plain"))
        assert await talk.files.sent(door["id"]) is None and door["id"] in talk.files.offered
        # Said twice at once that it was sent: taken in once, and kept.
        aws.looked = None
        one, two = await asyncio.gather(talk.files.sent(door["id"]), talk.files.sent(door["id"]))
        assert [bool(one), bool(two)] == [True, False] and one and (await talk.files.read(one.id))[1] == b"2"
        # The bucket cannot be asked: the page's file is not taken (it is told so), and the offer stands; nor does
        # what cannot be removed stop the offers being withdrawn, twice at once.
        down = [await talk.files.offer(f"{n}.txt", "text/plain", 1, "たろう") for n in range(2)]
        aws.down = True
        assert await talk.files.sent(down[0]["id"]) is None and down[0]["id"] in talk.files.offered
        await asyncio.gather(talk.files._lapse(every=True), talk.files._lapse(every=True))
        assert not talk.files.offered
        aws.down = False
        # An offer nothing was taken from, withdrawn: what had arrived for it is removed.
        late = await talk.files.offer("late.txt", "text/plain", 1, "たろう")
        aws.objects[f"some/where/incoming/room1/{late['id']}"] = (b"x", "text/plain")
        await talk.close()
        # (What was sent again after it was taken stays under incoming/: the bucket's lifecycle rule removes it.)
        assert sorted(aws.objects) == sorted([arrives, kept, f"some/where/kept/room1/{picture.id}", f"some/where/kept/room1/{one.id}"])
        with pytest.raises(KeyError):
            store.door("../room1/x", "text/plain", "x")

    asyncio.run(scenario())
    with pytest.raises(ValueError, match="not a bucket"):
        files.S3.at("s3://Not_A_Bucket")
    for prefix in ("a/../b", "./a", "a//b", "a b"):
        with pytest.raises(ValueError, match="not a prefix"):
            files.S3.at(f"s3://a-bucket/{prefix}")


def test_files_go_through_a_runtime_only_in_a_bucket(capsys):
    from duplex_voice import arguments

    assert arguments.parse([*RUNTIME, "--files", "s3://a-bucket", "--code-interpreter"]).files == "s3://a-bucket"
    with pytest.raises(SystemExit):
        arguments.parse([*RUNTIME, "--files", "/tmp/files"])
    assert "needs s3://BUCKET" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        arguments.parse(["--sonic", "--files", "s3://a-bucket/a/../b"])
    assert "not a prefix" in capsys.readouterr().err


def test_a_bucket_is_named_to_the_page_by_a_host_of_its_own_in_every_region(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "test")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    for region in ("ap-northeast-1", "us-east-1"):
        store = files.S3.at("s3://a-bucket", region)
        assert store.origin == f"https://a-bucket.s3.{region}.amazonaws.com"
        assert store.door("room1/0123456789abcdef", "text/plain", "a.txt")["url"].startswith(store.origin)
    with pytest.raises(ValueError, match="no address of its own"):
        _ = files.S3.at("s3://a.dotted.bucket", "ap-northeast-1").origin
