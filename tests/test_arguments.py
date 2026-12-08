"""The command line: what it is by default, and what is refused because it cannot be had together."""

import pytest

from duplex_voice import server


@pytest.fixture(autouse=True)
def page(tmp_path, monkeypatch):
    """A page that has been built, wherever the tests are run."""
    (tmp_path / "index.html").write_text("")
    monkeypatch.setattr(server, "WEB", tmp_path)


def refused(capsys, *argv: str) -> str:
    with pytest.raises(SystemExit):
        server.arguments(list(argv))
    return capsys.readouterr().err


def test_with_nothing_asked_it_is_the_first_pipeline_on_this_machine():
    args = server.arguments([])
    assert (args.host, args.port) == ("127.0.0.1", 8787)
    assert not args.live and not args.sonic
    assert (args.asr, args.tts, args.claude) == ("whisper", "voicevox", "anthropic")


def test_a_runtime_listens_where_agentcore_asks():
    args = server.arguments(["--sonic", "--runtime", "--port", "9000"])
    assert (args.host, args.port) == ("0.0.0.0", 8080)


def test_a_runtime_is_nova_sonic(capsys):
    assert "--runtime needs --sonic" in refused(capsys, "--runtime")


def test_names_are_heard_by_transcribe(capsys):
    assert "--sonic-gate needs --sonic-transcribe" in refused(capsys, "--sonic", "--sonic-gate", "ずんだもん")
    assert server.arguments(["--sonic", "--sonic-transcribe", "--sonic-gate", "ずんだもん"]).sonic_gate == "ずんだもん"


def test_federation_is_anthropics(capsys):
    assert "--claude-federation needs --claude anthropic" in refused(capsys, "--claude", "bedrock", "--claude-federation")


def test_a_page_not_built_is_said_so(capsys, tmp_path):
    (tmp_path / "index.html").unlink()
    assert "npm --prefix web run build" in refused(capsys)
