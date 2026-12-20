"""Scripts for the expert, run somewhere apart: Amazon Bedrock AgentCore's Code Interpreter.

Nothing to set up on the AWS side: the interpreter is AWS's own (``aws.codeinterpreter.v1``), and a signed-in
principal with ``bedrock-agentcore:StartCodeInterpreterSession``, ``InvokeCodeInterpreter`` and
``StopCodeInterpreterSession`` on it may use it.

A room has one session, begun with its first script and kept between scripts (what one defined or wrote, the next
finds). Files of the conversation go in under ``in/``. Each script has a directory of its own for its results,
``out/1``, ``out/2``, ... (the script finds its path in ``OUT``): the expert is told what the script left there, and
attaches those it chooses (``files.attach_file``, by path).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from botocore.config import Config
from botocore.exceptions import ClientError
from strands import tool
from strands.types.tools import ToolContext

from .files import SIZE

INTERPRETER = "aws.codeinterpreter.v1"
IDLE = 900  # seconds without a script after which AWS ends a session
PATIENCE = 120  # seconds one call is waited for
RUNS = 4  # scripts for one answer
GIVEN = 20 * 1024 * 1024  # bytes of the files one script is given
PRINTED = 6000  # characters of what a script printed that the expert is told
IN, OUT = "in", "out"

# What is left under out/, as a list the script's own interpreter writes: {path: size}.
_LEFT = f"""import json, os
print(json.dumps({{os.path.join(d, f): os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk({OUT!r}) for f in fs}}))"""

_where: tuple[str, str | None] | None = None  # (region, profile); None: no scripts


def enable(region: str, profile: str | None) -> None:
    global _where
    _where = (region, profile)


def enabled() -> bool:
    return _where is not None


def _agentcore():
    from .aws import session

    if _where is None:
        raise RuntimeError("the code interpreter was not set up")
    region, profile = _where
    return session(profile).client(
        "bedrock-agentcore", region_name=region, config=Config(read_timeout=PATIENCE, retries={"total_max_attempts": 1})
    )  # asked once: asked again, a script would be run again


def _under(path: Any) -> bool:
    """Whether it is the path of a file under out/, written as the list writes one."""
    return isinstance(path, str) and path.startswith(f"{OUT}/") and not any(part in ("", ".", "..") for part in path.split("/")) and "\\" not in path


class Failed(Exception):
    """The interpreter could not be asked, or did not do what it was asked."""


class Gone(Failed):
    """The session is no longer there (AWS ends one that has been idle): nothing was run in it."""


class Sandbox:
    """One room's session with the interpreter. ``client``: what stands in for AWS's (the tests).

    Everything asked of it is done in one thread of its own, one thing after another: scripts share the session's
    files, and ending the session (``close``) waits its turn behind a script that is still running, so that no
    session is begun, or left, after it."""

    def __init__(self, client: Callable[[], Any] | None = None) -> None:
        self._make = client or _agentcore
        self._client: Any = None
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sandbox")
        self.session: str | None = None
        self.closed = False
        self.runs = 0  # scripts run: the one being run leaves its results under out/<this>
        self.left: dict[str, int] = {}  # what was under out/ after the last script: path -> size

    # ---- the calls, each made in the sandbox's thread (the client waits)

    def _invoke(self, name: str, **arguments: Any) -> dict:
        """One thing asked of the session: what it answered (``content``, ``structuredContent``, ``isError``)."""
        try:
            answer = self._client.invoke_code_interpreter(codeInterpreterIdentifier=INTERPRETER, sessionId=self.session, name=name, arguments=arguments)
            result: dict | None = None
            for event in answer["stream"]:
                if "result" in event:
                    result = event["result"]
                else:  # what went wrong, as the stream says it
                    kind, about = next(iter(event.items()))
                    said = f"{kind}: {about.get('message', '') if isinstance(about, dict) else about}"
                    raise Gone(said) if kind == "resourceNotFoundException" else Failed(said)
        except ClientError as error:
            raise (Gone if error.response.get("Error", {}).get("Code") == "ResourceNotFoundException" else Failed)(str(error)) from error
        if result is None:
            raise Failed(f"{name}: the interpreter answered nothing")
        return result

    def _done(self, name: str, **arguments: Any) -> dict:
        """``_invoke``, of something that is to succeed: raises ``Failed`` where the interpreter says it did not."""
        result = self._invoke(name, **arguments)
        if result.get("isError"):
            raise Failed(f"{name}: {''.join(block.get('text', '') for block in result.get('content', []))[:300]}")
        return result

    def _start(self) -> None:
        if self._client is None:
            self._client = self._make()
        self.session = self._client.start_code_interpreter_session(codeInterpreterIdentifier=INTERPRETER, sessionTimeoutSeconds=IDLE)["sessionId"]
        self.left = {}
        self._done("executeCommand", command=f"mkdir -p {IN} {OUT}")

    def _run(self, code: str, given: list[tuple[str, bytes]]) -> dict:
        if self.closed:
            raise Failed("the conversation is over")
        if self.session is None:
            self._start()
        self.runs += 1
        into, self.left = f"{OUT}/{self.runs}", {}  # what was listed is not what is there, once a script has run
        try:
            ran = self._execute(code, given, into)
        except Gone as gone:  # ended for being idle, and so nothing was run: once more, in a new one
            print(f"  (the code interpreter's session is begun again: {gone})", flush=True)
            self._start()
            ran = self._execute(code, given, into)
        told = ran.get("structuredContent") or {}
        printed = told.get("stdout") or "".join(block.get("text", "") for block in ran.get("content", []) if block.get("type") == "text")
        failed = bool(ran.get("isError")) or bool(told.get("exitCode"))
        return {"stdout": printed, "stderr": told.get("stderr") or "", "failed": failed, "into": into, "left": self._listed(into)}

    def _execute(self, code: str, given: list[tuple[str, bytes]], into: str) -> dict:
        # The script's directory, with nothing in it (a script before may have written where this one is to). Apart
        # from the script, whose lines are then numbered as the expert wrote them.
        self._done("executeCode", code=f"import os, shutil; OUT = {into!r}; shutil.rmtree(OUT, ignore_errors=True); os.makedirs(OUT)", language="python")
        if given:
            self._done("writeFiles", content=[{"path": f"{IN}/{name}", "blob": data} for name, data in given])
        return self._invoke("executeCode", code=code, language="python")

    def _listed(self, into: str) -> list[tuple[str, int]]:
        """What the script left in its directory: (path, size). All of out/ is listed, for ``fetch``: a file of a
        script before can be attached as it is now."""
        listed = (self._done("executeCode", code=_LEFT, language="python").get("structuredContent") or {}).get("stdout", "")
        try:
            now = json.loads(listed.strip().splitlines()[-1])
            # The list is written where the script ran, and so by what the script may have changed: nothing is taken
            # from it but paths under out/.
            if not isinstance(now, dict) or any(not _under(path) or type(size) is not int for path, size in now.items()):
                raise ValueError
        except (ValueError, IndexError) as error:
            raise Failed(f"what is under {OUT}/ could not be listed: {listed[:200]}") from error
        self.left = now
        return [(path, size) for path, size in now.items() if path.startswith(f"{into}/")]

    def _fetch(self, path: str) -> bytes:
        if self.closed or self.session is None:
            raise Failed("スクリプトがまだ実行されていない")
        # Only what the last listing showed, of a size a file of the conversation may have: nothing else is read.
        if path not in self.left:
            raise Failed(f"{path} は {OUT}/ の下にない（最後のスクリプトが終わった時点）")
        if not 0 < self.left[path] <= SIZE:
            raise Failed(f"{path} は空か、大きすぎる（1 件 {SIZE >> 20} MB まで）")
        for block in self._done("readFiles", paths=[path]).get("content", []):  # each says which it is: file:///out/...
            resource = block.get("resource") or {}
            blob, text = resource.get("blob"), resource.get("text")
            if str(resource.get("uri", "")).removeprefix("file:///") == path and (blob is not None or text is not None):
                return bytes(blob) if blob is not None else str(text).encode("utf-8")
        raise Failed(f"{path} を取り出せなかった")

    def _stop(self) -> None:
        self.closed = True
        if self.session and self._client:
            self._client.stop_code_interpreter_session(codeInterpreterIdentifier=INTERPRETER, sessionId=self.session)
        self.session = None

    # ---- asked of it

    async def run(self, code: str, given: list[tuple[str, bytes]] | None = None) -> dict:
        """Run a Python script, with ``given`` (name, bytes) put under in/ first: what it printed (``stdout``,
        ``stderr``), whether it failed, the directory it had for its results (``into``) and what it left there
        (``left``: path, size). Raises ``Failed``."""
        return await self._do(self._run, code, given or [])

    async def fetch(self, path: str) -> bytes:
        """A file under out/, as the last script left it. Raises ``Failed`` (not there when it ended, empty, too
        large, or not given when asked for)."""
        return await self._do(self._fetch, path)

    async def _do(self, work: Callable[..., Any], *given: Any) -> Any:
        try:
            return await asyncio.get_running_loop().run_in_executor(self._thread, work, *given)
        except Failed:
            raise
        except Exception as error:
            raise Failed(str(error)) from error

    async def close(self) -> None:
        """The session is ended, if one was begun: after whatever is still being done in it."""
        try:
            await asyncio.get_running_loop().run_in_executor(self._thread, self._stop)
        except Exception as error:  # noqa: BLE001 - it ends by itself, after IDLE
            print(f"  (the code interpreter's session was not stopped: {error})", flush=True)
        finally:
            self._thread.shutdown(wait=False)


def _cut(text: str) -> str:
    return text if len(text) <= PRINTED else f"{text[:PRINTED]}\n…（全 {len(text)} 字のうち最初の {PRINTED} 字）"


@tool(context=True)
async def run_script(code: str, tool_context: ToolContext, files: list[str] | None = None) -> str:
    """Python のスクリプトを、隔離された実行環境で動かす。計算、データの集計や変換、グラフの作成、添付されたファイルの処理に使う。

    環境は会話のあいだ保たれ、前のスクリプトの変数やファイルが残る。ただし 15 分ほど使わないと作り直され、変数もファイルも消える（そのときは必要なものを作り直す）。pandas、numpy、matplotlib などが使える。ネットワークには出られない。
    files に指定した添付は in/ の下に、もとの名前で置かれる。相手に渡すファイルは、変数 OUT が指すディレクトリの下に書く（plt.savefig(f"{OUT}/plot.png") など）。
    OUT は実行ごとに別のディレクトリ（out/1、out/2、…）で、スクリプトの前に定義されている。
    返るのは標準出力と標準エラー、OUT の下にできたファイルのパスの一覧。ファイルは自動では添付されない。相手に見せるものは attach_file の path で添付する。

    Args:
        code: 実行する Python のコード。結果は print する。
        files: in/ に置く添付の id。
    """
    state = tool_context.invocation_state
    talk = state["talk"]
    if state.get("runs", RUNS) <= 0:
        return "スクリプトの実行はここまで。いま分かっていることで答える。"
    state["runs"] = state.get("runs", RUNS) - 1
    # Which files it is given, settled before any is read: each once, not more than GIVEN in all, and two of one name
    # under two names.
    wanted = list(dict.fromkeys(one.strip() for one in files or []))
    if missing := [one for one in wanted if one not in talk.files.kept]:
        return f"そのファイルはない: {'、'.join(missing)}"
    if sum(talk.files.kept[one].size for one in wanted) > GIVEN:
        return f"一度に渡せるファイルは合わせて {GIVEN >> 20} MB まで。"
    given: list[tuple[str, bytes]] = []
    for one in wanted:
        try:
            file, data = await talk.files.read(one)
        except (KeyError, FileNotFoundError):
            return f"そのファイルはない: {one}"
        given.append((file.name if file.name not in {name for name, _ in given} else f"{file.id[:6]}-{file.name}", data))
    state["note"]("スクリプトを実行" + (f"（{'、'.join(name for name, _ in given)}）" if given else ""))
    try:
        ran = await talk.sandbox.run(code, given)
    except Failed as failed:
        return f"実行できなかった: {failed}"
    return "\n".join(
        part
        for part in (
            "失敗した。" if ran["failed"] else "",
            f"{IN}/ に置いた: {'、'.join(name for name, _ in given)}" if given else "",
            f"標準出力:\n{_cut(ran['stdout'])}" if ran["stdout"].strip() else "標準出力: なし",
            # (An error is written to both: told once.)
            f"標準エラー:\n{_cut(ran['stderr'])}" if ran["stderr"].strip() and ran["stderr"] != ran["stdout"] else "",
            f"{ran['into']}/ にできたファイル（まだ添付していない）: {'、'.join(f'{path}（{size} バイト）' for path, size in ran['left'])}"
            if ran["left"]
            else "",
        )
        if part
    )
