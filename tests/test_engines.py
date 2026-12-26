"""What the server's arguments make of the engine: what the pages are told of it, and the voice a page gets."""

import asyncio
from typing import Any

import pytest

from duplex_voice import arguments, live, llm, nova, server, voice
from duplex_voice.engines import Engine

GATE = ("--sonic-transcribe", "--sonic-gate", "ずんだもん,ずんだ")


def engine(monkeypatch, tmp_path, *argv: str) -> Engine:
    (tmp_path / "index.html").write_text("")
    monkeypatch.setattr(arguments, "WEB", tmp_path)

    async def made() -> Engine:
        app = server.application(arguments.parse(["--pages", str(tmp_path / "pages"), *argv]))

        async def speakers() -> list[dict]:
            return [{"id": 3, "name": "ずんだもん"}]

        if "tts" in app:
            monkeypatch.setattr(app["tts"], "speakers", speakers)
        return app["engine"]

    return asyncio.run(made())


OWN = {"nods": False, "webrtc": False, "continuous": False, "gate": None}  # of a voice model, unless said otherwise
PIPELINE = {**OWN, "says": "haiku", "nods": True}
SONIC = {**OWN, "engine": "nova-sonic", "label": "Nova Sonic", "says": "sonic", "default": nova.VOICES[0][0], "persona": voice.PERSONA}
READ = {**SONIC, "engine": "nova-sonic-voicevox", "label": "Nova Sonic × VOICEVOX", "default": 3, "persona": llm.DEFAULT_PERSONA}
LIVE = {**OWN, "engine": "gpt-live", "label": "GPT-Live", "says": "gpt-live", "webrtc": True, "continuous": True}


@pytest.mark.filterwarnings("ignore::aiohttp.web.NotAppKeyWarning")
@pytest.mark.parametrize(
    ("argv", "told"),
    [
        ([], {**PIPELINE, "engine": "voicevox", "label": "VOICEVOX", "default": 3, "persona": llm.DEFAULT_PERSONA}),
        (["--speaker", "0", "--persona", "P"], {**PIPELINE, "engine": "voicevox", "label": "VOICEVOX", "default": 0, "persona": "P"}),
        (["--tts", "polly"], {**PIPELINE, "engine": "polly", "label": "Polly", "default": 0, "persona": voice.PERSONA}),
        (["--live"], {**LIVE, "default": live.VOICES[0][0], "persona": voice.PERSONA}),
        (["--sonic"], SONIC),
        (["--sonic", *GATE, "--sonic-gate-start", "off"], {**SONIC, "gate": {"name": "ずんだもん", "on": False}}),
        (["--sonic", "--sonic-voice", "voicevox"], READ),
    ],
)
def test_the_pages_are_told_of_the_engine_the_server_was_started_with(monkeypatch, tmp_path, argv, told):
    offer: dict[str, Any] = asyncio.run(engine(monkeypatch, tmp_path, *argv).offer())
    voices = [one["id"] for one in offer.pop("speakers")]
    assert offer == told
    assert voices == [3] or offer["default"] in voices  # (a voice of the other's own: whichever it has)


@pytest.mark.filterwarnings("ignore::aiohttp.web.NotAppKeyWarning")
def test_a_page_gets_the_voice_it_names_where_there_is_one(monkeypatch, tmp_path):
    first = nova.VOICES[0][0]
    own = engine(monkeypatch, tmp_path, "--sonic")
    assert own.chosen("matthew") == ("matthew", 0) and own.chosen("nobody") == own.chosen(None) == (first, 0)
    read = engine(monkeypatch, tmp_path, "--sonic", "--sonic-voice", "voicevox", "--speaker", "8")
    assert read.chosen("1") == (first, 1) and read.chosen("nobody") == read.chosen(None) == (first, 8)
    # The first pipeline settles it by itself, and refuses one there is not.
    pipeline = engine(monkeypatch, tmp_path)
    assert pipeline.chosen("nobody") == ("nobody", 0) and pipeline.chosen(None) == ("", 0)
