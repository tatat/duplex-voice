"""The command line: what it is by default, and what is refused because it cannot be had together."""

import asyncio

import pytest
from conftest import RUNTIME

from duplex_voice import arguments, server
from duplex_voice.room import handler


@pytest.fixture(autouse=True)
def page(tmp_path, monkeypatch):
    """A page that has been built, wherever the tests are run."""
    (tmp_path / "index.html").write_text("")
    monkeypatch.setattr(arguments, "WEB", tmp_path)


def refused(capsys, *argv: str) -> str:
    with pytest.raises(SystemExit):
        arguments.parse(list(argv))
    return capsys.readouterr().err


def test_with_nothing_asked_it_is_the_first_pipeline_on_this_machine():
    args = arguments.parse([])
    assert (args.host, args.port) == ("127.0.0.1", 8787)
    assert not args.live and not args.sonic
    assert (args.asr, args.tts, args.claude) == ("whisper", "voicevox", "anthropic")


def test_a_runtime_listens_where_agentcore_asks():
    args = arguments.parse([*RUNTIME, "--port", "9000"])
    assert (args.host, args.port) == ("0.0.0.0", 8080)


def test_a_runtime_is_nova_sonic(capsys):
    assert "--runtime needs --sonic" in refused(capsys, "--runtime")


def test_names_are_heard_by_transcribe(capsys):
    assert "--sonic-gate needs --sonic-transcribe" in refused(capsys, "--sonic", "--sonic-gate", "ずんだもん")
    assert arguments.parse(["--sonic", "--sonic-transcribe", "--sonic-gate", "ずんだもん"]).sonic_gate == "ずんだもん"


def test_federation_is_anthropics(capsys):
    assert "--claude-federation needs --claude anthropic" in refused(capsys, "--claude", "bedrock", "--claude-federation")


def test_a_page_not_built_is_said_so(capsys, tmp_path):
    (tmp_path / "index.html").unlink()
    assert "npm --prefix web run build" in refused(capsys)


def test_one_engine_listens_and_speaks(capsys):
    assert "one of them" in refused(capsys, "--live", "--sonic")


def test_what_is_nova_sonics_needs_it(capsys):
    assert "need --sonic" in refused(capsys, "--sonic-transcribe", "--sonic-gate", "ずんだもん")
    assert "need --sonic" in refused(capsys, "--sonic-voice", "voicevox")


def test_models_are_named_for_bedrock(capsys):
    assert "need --claude bedrock" in refused(capsys, "--claude-deep", "some-model")
    assert arguments.parse(["--claude", "bedrock", "--claude-fast", "some-model"]).claude_fast == "some-model"


@pytest.mark.parametrize("speed", ["0", "nan", "-1", "5"])
def test_a_speed_the_voices_do_not_have(capsys, speed):
    assert "--speed is between" in refused(capsys, f"--speed={speed}")


def test_an_engine_is_started_where_the_address_says(capsys):
    assert "a host and a port" in refused(capsys, "--engine", "/opt/run", "--tts-url", "http://localhost")
    assert "first pipeline" in refused(capsys, "--engine", "/opt/run", "--sonic")
    assert "first pipeline" in refused(capsys, "--engine", "/opt/run", "--tts", "polly")
    assert arguments.parse(["--engine", "/opt/run", "--tts-url", "http://[::1]:50021"]).engine == "/opt/run"


@pytest.mark.filterwarnings("ignore::aiohttp.web.NotAppKeyWarning")
@pytest.mark.parametrize(
    ("argv", "socket", "there", "not_there"),
    [
        ([], handler.socket, set(), {"/invocations", "/ping"}),
        (["--live"], handler.socket, set(), {"/invocations", "/ping"}),
        (["--sonic"], handler.socket, set(), {"/invocations", "/ping"}),
        (RUNTIME, server._runtime_socket, {"/ping", "/invocations"}, set()),
    ],
)
def test_the_socket_is_at_one_address_and_only_a_runtime_has_a_runtimes_doors(argv, socket, there, not_there, tmp_path):
    async def routes() -> list[tuple[str, str, object]]:
        app = server.application(arguments.parse(["--pages", str(tmp_path), *argv]))
        return [(route.method, route.resource.canonical, route.handler) for route in app.router.routes() if route.resource is not None]

    given = asyncio.run(routes())
    found = {path for _, path, _ in given}
    assert [handler for method, path, handler in given if method == "GET" and path.startswith("/ws")] == [socket]
    assert there <= found and not (not_there & found)
    assert {"/", "/api/speakers"} <= found
