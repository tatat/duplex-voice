"""The first pipeline's conversation at its edges: put aside in the middle of a turn, not heard, nothing to say."""

import asyncio
import json
import struct
from typing import Any, cast

import numpy as np
import pytest

from duplex_voice import conversation as conversation_module
from duplex_voice import server
from duplex_voice.conversation import Conversation, Options

AUDIO = np.zeros(1600, dtype=np.float32)


class Socket:
    """Stands in for the page: keeps what it is sent."""

    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.closed = False

    async def send_json(self, message: dict) -> None:
        self.sent.append(message)

    async def close(self) -> None:
        self.closed = True

    async def send_bytes(self, frame: bytes) -> None:
        length = struct.unpack("<I", frame[:4])[0]
        self.sent.append(json.loads(frame[4 : 4 + length]))

    def kinds(self) -> list[str]:
        """The conversation as the page is told it (where the creature is, which goes on beside it, apart: ``creature``)."""
        told = [m for m in self.sent if m.get("type") != "character.state"]
        return [f"state {m['state']}" if m.get("type") == "state" else m.get("type", "voice") for m in told]

    def creature(self) -> list[dict]:
        return [m for m in self.sent if m.get("type") == "character.state"]


class Recognizer:
    """Hears ``text`` in anything, once ``heard`` is set; ``fail`` is raised instead."""

    def __init__(self, text: str = "今日はいい天気だね", fail: Exception | None = None) -> None:
        self.text, self.fail = text, fail
        self.heard = asyncio.Event()
        self.heard.set()
        self.closed, self.after_close = False, 0

    def feed(self, pcm) -> None: ...

    def begin(self, keep: bool = False) -> None: ...

    async def recognize(self, audio) -> dict:
        try:
            await self.heard.wait()
        finally:
            self.after_close += self.closed
        if self.fail:
            raise self.fail
        return {"text": self.text, "seconds": 0.1}

    async def close(self) -> None:
        self.closed = True


class Voice:
    async def synthesize(self, text: str, speaker: int) -> np.ndarray:
        return np.zeros(240, dtype=np.float32)


async def clips(speaker: int) -> dict:
    return {}


@pytest.fixture
def written(monkeypatch):
    """What the model writes in answer: the test sets it, and may hold it back with ``gate``."""
    reply: dict[str, Any] = {"deltas": ["そうだね。", "散歩に行こう。"], "gate": None, "asked": 0}

    async def fast(base, messages, begun="", neutral=False):
        reply["asked"] += 1
        reply["told"] = messages
        if reply["gate"] is not None:
            try:
                await reply["gate"].wait()
            finally:
                if reply.get("slow"):
                    await reply["slow"].wait()
        for delta in reply["deltas"]:
            yield delta

    async def direct(turns):  # Haiku, asked what the creature should do on what is said: by default, nothing
        reply.setdefault("directed", []).append(turns)
        return reply.get("move")

    monkeypatch.setattr(conversation_module.llm, "fast", fast)
    monkeypatch.setattr(conversation_module.llm, "base_prompt", lambda persona: "")
    monkeypatch.setattr(conversation_module.character, "direct", direct)
    return reply


async def begun(recognizer: Recognizer, **options) -> tuple[Conversation, Socket]:
    socket = Socket()
    made = Conversation(cast(Any, socket), lambda: recognizer, Voice(), clips, Options(opener="off", filler_ms=0, **options))
    await made._control({"type": "start"})
    return made, socket


def turn(made: Conversation) -> asyncio.Task:
    """The user said something and stopped: as the microphone's end of an utterance does it."""
    draft = made._draft(AUDIO)
    draft.committed.set()
    made.committed = draft
    return made._spawn(made._deliver(draft))


def test_a_turn_is_answered_a_phrase_at_a_time(written):
    async def scenario():
        made, socket = await begun(Recognizer())
        await turn(made)
        assert [m["text"] for m in socket.sent if "id" in m] == ["そうだね。", "散歩に行こう。"]
        assert socket.kinds()[-1] == "assistant_end"  # the page is told the reply is all there
        assert socket.kinds()[:2] == ["state idle", "user"]

    asyncio.run(scenario())


def test_the_creature_is_told_of_from_here_and_goes_on_with_what_it_is_doing_as_the_conversation_goes(written):
    async def scenario():
        written["move"] = {"type": "character", "do": "tea"}
        made, socket = await begun(Recognizer())
        assert [(m["to"], m["act"], m["mode"]) for m in socket.creature()] == [(None, "read", "life")]  # where a conversation finds it
        talk = made.talk
        assert talk and not talk.body.last_talk
        await turn(made)
        heard = talk.body.last_talk
        assert heard and not talk.body.talk_until  # spoken to: when is kept, for how long it stays at what it went to do
        # The model is told where its body is, with what was said; what is kept of the conversation is the words alone.
        assert written["told"][-1]["content"] == "今日はいい天気だね\n<system-reminder>あなたの体のいま：ソファにいる。していること：本を読む</system-reminder>"
        assert made.history[-1] == {"role": "user", "content": "今日はいい天気だね"} and talk.turns[-1]["text"] == "今日はいい天気だね"
        unit = next(m["id"] for m in socket.sent if "id" in m)
        assert len(socket.creature()) == 1  # nothing said yet, as far as the page has played
        await made._control({"type": "played", "id": unit, "done": False})
        assert talk.body.talk_until > heard and talk.turns[-1] == {"role": "assistant", "text": "そうだね。"}  # as it begins to be heard
        # Haiku reads what was said for something to go and do, and that is done, and kept with what was said.
        async with asyncio.timeout(2):
            while talk.director and talk.director.busy:
                await asyncio.sleep(0)
        told = socket.creature()
        assert (told[-1]["to"], told[-1]["act"], told[-1]["mode"]) == ("kitchen", "tea", "away")
        assert [t["text"] for t in written["directed"][0]] == ["今日はいい天気だね", "そうだね。"]
        assert talk.turns[-1]["events"] == ["お茶を淹れるため、キッチンへ向かった"]
        # A piece of a phrase that comes without words (the rest of one being made) is nothing said: Haiku is not asked again.
        made.units[99] = ""
        await made._control({"type": "played", "id": 99, "done": False})
        assert len(written["directed"]) == 1 and talk.director and not talk.director.busy
        # While the deep model writes, the creature is at its desk: once the turn it writes for is taken as over.
        guess = conversation_module.Draft(AUDIO)
        async with made._desk(guess):
            await asyncio.sleep(0)
            assert socket.creature()[-1]["mode"] == "away" and not talk.waiting  # a guess: nobody is asked yet
            guess.committed.set()
            async with asyncio.timeout(2):
                while socket.creature()[-1]["mode"] != "think":
                    await asyncio.sleep(0)
            assert socket.creature()[-1]["to"] == "desk" and talk.waiting == 1
        assert not talk.waiting and not talk.body.thinking
        count = len(socket.creature())
        await made._control({"type": "stop"})
        await asyncio.sleep(0)
        assert made.talk is None and len(socket.creature()) == count and not made._tasks  # its life ends with the conversation
        assert talk.life is None

    asyncio.run(scenario())


def test_what_was_not_made_out_is_an_error_on_the_page_and_not_silence(written):
    async def scenario():
        made, socket = await begun(Recognizer(fail=RuntimeError("the recognizer is gone")))
        await turn(made)
        assert {"type": "error", "message": "RuntimeError: the recognizer is gone"} in socket.sent
        assert socket.kinds()[-1] == "state idle" and not written["asked"]

    asyncio.run(scenario())


def test_a_reply_with_nothing_to_say_does_not_leave_the_page_waiting(written):
    async def scenario():
        written["deltas"] = ["（うなずく）"]
        made, socket = await begun(Recognizer())
        await turn(made)
        assert socket.kinds()[-2:] == ["state thinking", "assistant_end"]
        assert not any("id" in m for m in socket.sent)

    asyncio.run(scenario())


def test_nothing_of_a_conversation_is_left_working_when_it_is_put_aside():
    async def scenario():
        recognizer = Recognizer()
        recognizer.heard.clear()  # the turn was taken as over, and its words are still being made out
        made, _ = await begun(recognizer)
        delivering = turn(made)
        writing = cast(asyncio.Task, cast(Any, made.committed).task)
        await asyncio.sleep(0)
        await made._stop()
        assert delivering.done() and writing.cancelled() and not made._tasks
        assert recognizer.closed and not recognizer.after_close  # closed after the last of them had let go of it

    asyncio.run(scenario())


def test_begun_again_on_the_same_page_the_old_reply_is_cleared_and_its_numbers_are_not_used_again(written):
    async def scenario():
        written["deltas"] = ["そうだね。", "散歩に行こう。", "どこがいい？"]
        made, socket = await begun(Recognizer(), fast_sentences=3)
        await turn(made)
        first = [m["id"] for m in socket.sent if "id" in m]
        assert made.replying  # sent, and not yet played
        await made._control({"type": "start"})
        assert socket.kinds()[-2:] == ["clear", "state idle"] and not made.replying
        await turn(made)
        second = [m["id"] for m in socket.sent if "id" in m][len(first) :]
        assert second and min(second) > max(first)

    asyncio.run(scenario())


def test_a_reply_put_in_the_place_of_another_can_itself_be_cut(written):
    async def scenario():
        written["gate"], written["slow"] = asyncio.Event(), asyncio.Event()  # the model never answers, and is slow to let go
        made, _ = await begun(Recognizer())
        first = turn(made)
        while not written["asked"]:
            await asyncio.sleep(0)
        second = turn(made)
        while not first.cancelling():
            await asyncio.sleep(0)
        second.cancel()  # while it waits for the first to end
        written["slow"].set()
        await asyncio.wait([first, second])
        assert first.cancelled() and second.cancelled()

    asyncio.run(scenario())


def test_the_sounds_that_fill_a_wait_are_made_once_for_all_who_ask_at_once(monkeypatch):
    async def scenario():
        made, release = 0, asyncio.Event()

        async def make_clips(tts, speaker):
            nonlocal made
            made += 1
            await release.wait()
            if made == 1:
                raise RuntimeError("the voice does not answer")
            return {"filler": []}

        monkeypatch.setattr(server, "make_clips", make_clips)
        app: Any = {"clips": {}, "tts": None, "voices": {3}}
        asking = [asyncio.ensure_future(server._clips(app, 3)) for _ in range(3)]
        await asyncio.sleep(0)
        asking[0].cancel()  # one of them goes away: the others still get theirs
        release.set()
        results = await asyncio.gather(*asking, return_exceptions=True)
        assert made == 1 and isinstance(results[0], asyncio.CancelledError)
        assert all(isinstance(result, RuntimeError) for result in results[1:])
        assert await server._clips(app, 3) == {"filler": []} and made == 2  # not made: tried again, and then kept
        assert await server._clips(app, 3) == {"filler": []} and made == 2

    asyncio.run(scenario())


def test_a_voice_there_is_not_begins_nothing_and_nothing_is_made_for_it(written):
    async def scenario():
        made = 0

        class Polly:
            async def speakers(self):
                return [{"id": 0, "name": "one"}, {"id": 1, "name": "two"}]

        async def make_clips(tts, speaker):
            nonlocal made
            made += 1
            return {}

        app: Any = {"clips": {}, "tts": Polly()}
        original, server.make_clips = server.make_clips, make_clips
        try:
            socket = Socket()
            talk = Conversation(cast(Any, socket), Recognizer, Voice(), lambda speaker: server._clips(app, speaker), Options())
            for asked in (7, 8, -1, None, "x"):
                await talk._control({"type": "start", "speaker": asked})
                assert socket.kinds()[-1] == "error" and not talk.started and socket.closed
            assert not made and not app["clips"]
            await talk._control({"type": "start", "speaker": 1})
            assert talk.started and made == 1 and list(app["clips"]) == [1]
        finally:
            server.make_clips = original

    asyncio.run(scenario())


def test_an_answer_begun_before_more_of_the_last_reply_was_heard_is_written_again(written):
    async def scenario():
        made, socket = await begun(Recognizer())
        await turn(made)
        said = [m["id"] for m in socket.sent if "id" in m]  # "そうだね。" and "散歩に行こう。", sent and not yet played
        written["deltas"], written["gate"] = ["いいね。"], asyncio.Event()
        draft = made._draft(AUDIO)  # the person speaks over it: an answer is begun, the model told nothing was heard
        while written["asked"] < 2:
            await asyncio.sleep(0)
        assert all(m["role"] == "user" for m in written["told"])  # nothing of the reply, as far as it knows
        await made._control({"type": "played", "id": said[0]})  # and meanwhile the first phrase is heard after all
        draft.committed.set()
        made.committed = draft
        written["gate"].set()
        await made._spawn(made._deliver(draft))
        assert written["asked"] == 3  # asked again, for the conversation as it was heard
        assert written["told"][-2]["content"] == "そうだね。" and written["told"][-1]["content"].startswith("今日はいい天気だね\n<system-reminder>")
        assert [m["text"] for m in socket.sent if "id" in m][-1] == "いいね。"

    asyncio.run(scenario())
