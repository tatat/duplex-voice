"""The first pipeline as a conversation's engine, at its edges: closed in the middle of a turn, not heard, nothing to say."""

import asyncio
from typing import Any, cast

import numpy as np
import pytest
from conftest import shelf

from duplex_voice import character, server
from duplex_voice import conversation as conversation_module
from duplex_voice.conversation import Conversation, Options
from duplex_voice.speaker import Brief, Speaker, Unsupported
from duplex_voice.talk import Talk

AUDIO = np.zeros(1600, dtype=np.float32)


class Room:
    """Stands in for the conversation (speaker.Listener): keeps what the engine reports, in order."""

    def __init__(self, voice: str = "", meeting: str | None = None) -> None:
        self.got: list[tuple] = []  # what it was told, in order
        self.pages: list[dict] = []  # what the pages would be sent (the creature)
        self.talk = Talk(self.send_json, shelf())
        self.voice_asked, self.meeting = voice, meeting
        self.who: Any = None  # whose microphone the engine is given

    async def send_json(self, message: dict) -> None:
        self.pages.append(message)

    def brief(self) -> Brief:
        return Brief("", self.voice_asked, many=False, meeting=self.meeting, own_voice=True, backchannel=True, direct=None)

    def told(self) -> tuple[list[dict], str]:
        return [], ""

    def whose(self) -> Any:
        return self.who

    def speech(self, began: bool, who: Any = None) -> None:
        self.got.append(("speech", began))

    async def heard(self, text: str, who: Any = None) -> None:
        self.got.append(("heard", text, who) if who else ("heard", text))
        self.talk.heard(text)

    async def saying(self, text: str, asked: dict | None = None, unit: object = None) -> None:
        self.got.append(("saying", text, unit))
        self.talk.saying(text)

    async def voice(self, pcm: bytes, unit: object = None) -> None:
        self.got.append(("voice", unit))

    async def voice_over(self, unit: object = None) -> None:
        self.got.append(("over", unit))

    async def hold_voice(self, on: bool) -> None:
        self.got.append(("hold", on))

    async def interrupted(self, ended: bool = False) -> bool:
        self.got.append(("interrupted", ended))
        return True

    def tell(self, text: str, key: str = "", done: bool = False) -> None:
        self.got.append(("tell", text))

    def kinds(self) -> list[str]:
        return [what[0] for what in self.got]

    def units(self) -> list[int]:
        return [what[1] for what in self.got if what[0] == "voice"]

    def creature(self) -> list[dict]:
        return [m["event"] for m in self.pages if m.get("type") == "stage.event" and m["event"]["kind"] == "op"]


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

    async def direct(turns, definition):  # Haiku, asked what the creature should do on what is said: by default, nothing
        reply.setdefault("directed", []).append(turns)
        return reply.get("move")

    monkeypatch.setattr(conversation_module.llm, "fast", fast)
    monkeypatch.setattr(conversation_module.llm, "base_prompt", lambda persona: "")
    monkeypatch.setattr(conversation_module.character, "direct", direct)
    return reply


async def begun(recognizer: Recognizer, **options) -> tuple[Conversation, Room]:
    room = Room()
    made = Conversation(cast(Any, room), lambda: recognizer, Voice(), clips, Options(opener="off", filler_ms=0, **options))
    engine: Speaker = made  # it is one
    await engine.open()
    await room.talk.start()
    return made, room


def turn(made: Conversation) -> asyncio.Task:
    """The user said something and stopped: as the microphone's end of an utterance does it."""
    draft = made._draft(AUDIO)
    draft.committed.set()
    made.committed = draft
    return made._spawn(made._deliver(draft))


def test_a_turn_is_answered_a_phrase_at_a_time_and_its_words_are_said_as_a_page_begins_to_play_them(written):
    async def scenario():
        made, room = await begun(Recognizer())
        await turn(made)
        first, second = room.units()
        assert room.kinds() == ["heard", "voice", "over", "voice", "over"] and made.busy  # given, and not yet played
        made.played(first, False)
        made.played(first, False)  # said again (a second page): once
        await asyncio.sleep(0)
        assert [what for what in room.got if what[0] == "saying"] == [("saying", "そうだね。", None)]
        made.played(first, True)
        made.played(second, False)
        made.played(second, True)
        await asyncio.sleep(0)
        assert room.got[-1] == ("saying", "散歩に行こう。", None) and not made.busy  # (heard already: of no unit)
        made.pending.add(7)
        made.played(7, True)  # dropped unplayed by the pages: done with, and nothing of it is said
        assert not made.busy and room.got[-1][1] == "散歩に行こう。"
        await room.talk.close()
        await made.close()

    asyncio.run(scenario())


def test_the_creature_goes_on_with_what_it_is_doing_as_the_conversation_goes(written):
    async def scenario():
        written["move"] = {"type": "character", "do": {"what": "tea"}}
        made, room = await begun(Recognizer())
        talk = room.talk
        of = lambda kind: [event for event in talk.body.history if isinstance(event, kind)]  # noqa: E731
        assert not of(character.Heard)
        await turn(made)
        assert of(character.Heard) and not of(character.Said)  # spoken to: when is kept, for how long it stays at what it went to do
        # The model is told where its body is, with what was said; what is kept of the conversation is the words alone.
        assert (
            written["told"][-1]["content"]
            == "今日はいい天気だね\n<system-reminder>What your body did last: the creature went to the sofa to read a book</system-reminder>"
        )
        assert made.history[-1] == {"role": "user", "content": "今日はいい天気だね"} and talk.turns[-1]["text"] == "今日はいい天気だね"
        unit = room.units()[0]
        count = len(room.creature())  # nothing said yet, as far as a page has played
        made.played(unit, False)
        await asyncio.sleep(0)
        assert of(character.Said) and talk.turns[-1]["text"] == "そうだね。"  # as it begins to be heard
        # Haiku reads what was said for something to go and do, and that is done, and kept with what was said.
        async with asyncio.timeout(2):
            while talk.director.busy:
                await asyncio.sleep(0)
        told = room.creature()
        assert len(told) > count and (told[-1]["name"], told[-1]["args"], told[-1]["why"]) == ("do", {"what": "tea"}, "said")
        assert [t["text"] for t in written["directed"][0]] == ["今日はいい天気だね", "そうだね。"]
        assert talk.events()[id(talk.turns[-1])] == ["the creature went to the kitchen to make tea"]
        # A piece of a phrase that comes without words (the rest of one being made) is nothing said.
        made.units[99] = ""
        made.played(99, False)
        await asyncio.sleep(0)
        assert len([what for what in room.got if what[0] == "saying"]) == 1
        # While the deep model writes, the creature is at its desk: once the turn it writes for is taken as over.
        guess = conversation_module.Draft(AUDIO)
        async with made._desk(guess):
            await asyncio.sleep(0)
            assert room.creature()[-1]["why"] == "said" and not talk.waiting  # a guess: nobody is asked yet
            guess.committed.set()
            async with asyncio.timeout(2):
                while room.creature()[-1]["why"] != "asked":
                    await asyncio.sleep(0)
            assert room.creature()[-1]["args"] == {"what": "research"} and talk.waiting == 1
        assert not talk.waiting and not talk.body.thinking
        await made.close()
        await talk.close()
        assert not made._tasks

    asyncio.run(scenario())


def test_what_was_not_made_out_is_told_and_not_silence(written):
    async def scenario():
        made, room = await begun(Recognizer(fail=RuntimeError("the recognizer is gone")))
        await turn(made)
        assert room.got[-1] == ("tell", "RuntimeError: the recognizer is gone") and not written["asked"]
        await room.talk.close()

    asyncio.run(scenario())


def test_a_reply_with_nothing_to_say_gives_no_voice(written):
    async def scenario():
        written["deltas"] = ["（うなずく）"]
        made, room = await begun(Recognizer())
        await turn(made)
        assert room.kinds() == ["heard"] and not made.busy
        await room.talk.close()

    asyncio.run(scenario())


def test_nothing_of_the_pipeline_is_left_working_when_it_is_closed():
    async def scenario():
        recognizer = Recognizer()
        recognizer.heard.clear()  # the turn was taken as over, and its words are still being made out
        made, room = await begun(recognizer)
        delivering = turn(made)
        writing = cast(asyncio.Task, cast(Any, made.committed).task)
        await asyncio.sleep(0)
        await made.close()
        assert delivering.done() and writing.cancelled() and not made._tasks
        assert recognizer.closed and not recognizer.after_close  # closed after the last of them had let go of it
        await room.talk.close()

    asyncio.run(scenario())


def test_what_it_is_told_goes_to_the_model_with_the_next_turn_and_is_known_from_then_on(written):
    async def scenario():
        made, room = await begun(Recognizer())
        await made.tell("部屋にもう 1 人入ってきた。")
        await turn(made)
        assert written["told"][-1]["content"].endswith("to read a book\n部屋にもう 1 人入ってきた。</system-reminder>")
        assert not made.notes  # given with a turn that was taken
        await turn(made)
        assert "入ってきた" not in written["told"][-1]["content"]
        with pytest.raises(Unsupported):
            await made.renew()
        await room.talk.close()

    asyncio.run(scenario())


def test_a_sentence_over_the_reply_holds_the_pages_and_the_turn_it_makes_clears_them(written):
    async def scenario():
        made, room = await begun(Recognizer())
        await turn(made)
        first = room.units()[0]
        made.played(first, False)
        made.paused = True  # (as the microphone does it, at a sentence over the reply)
        await turn(made)
        # What was heard of the reply is kept as said; the rest is dropped on the pages before the next is given.
        assert made.history[1] == {"role": "assistant", "content": "そうだね。"}
        assert ("interrupted", True) in room.got and room.kinds().index("interrupted") < room.kinds().index("voice", 5)
        await room.talk.close()

    asyncio.run(scenario())


def test_a_reply_put_in_the_place_of_another_can_itself_be_cut(written):
    async def scenario():
        written["gate"], written["slow"] = asyncio.Event(), asyncio.Event()  # the model never answers, and is slow to let go
        made, room = await begun(Recognizer())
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
        await room.talk.close()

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


def test_a_voice_there_is_not_or_a_meeting_begins_nothing_and_nothing_is_made_for_it(written):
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
            for room in (Room("7"), Room("-1"), Room("x"), Room("1", meeting="ずんだもん")):
                talk = Conversation(cast(Any, room), Recognizer, Voice(), lambda speaker: server._clips(app, speaker), Options())
                with pytest.raises(Unsupported):
                    await talk.open()
                assert not talk.started
            assert not made and not app["clips"]
            # A voice that is there; and with none asked for, the server's own.
            for room, voice in ((Room("1"), 1), (Room(""), 0)):
                talk = Conversation(cast(Any, room), Recognizer, Voice(), lambda speaker: server._clips(app, speaker), Options(speaker=0))
                await talk.open()
                assert talk.started and talk.speaker == voice
            assert made == 2 and sorted(app["clips"]) == [0, 1]
        finally:
            server.make_clips = original

    asyncio.run(scenario())


def test_an_answer_begun_before_more_of_the_last_reply_was_heard_is_written_again(written):
    async def scenario():
        made, room = await begun(Recognizer())
        await turn(made)
        said = room.units()  # "そうだね。" and "散歩に行こう。", given and not yet played
        written["deltas"], written["gate"] = ["いいね。"], asyncio.Event()
        draft = made._draft(AUDIO)  # the person speaks over it: an answer is begun, the model told nothing was heard
        while written["asked"] < 2:
            await asyncio.sleep(0)
        assert all(m["role"] == "user" for m in written["told"])  # nothing of the reply, as far as it knows
        made.played(said[0], False)  # and meanwhile the first phrase is heard after all
        draft.committed.set()
        made.committed = draft
        written["gate"].set()
        await made._spawn(made._deliver(draft))
        assert written["asked"] == 3  # asked again, for the conversation as it was heard
        assert written["told"][-2]["content"] == "そうだね。" and written["told"][-1]["content"].startswith("今日はいい天気だね\n<system-reminder>")
        made.played(room.units()[-1], False)
        await asyncio.sleep(0)
        assert room.got[-1][:2] == ("saying", "いいね。")
        await room.talk.close()

    asyncio.run(scenario())


def test_what_is_heard_is_whose_microphone_it_came_from_and_anothers_voice_is_not_made_part_of_it(written):
    async def scenario():
        recognizer = Recognizer()
        recognizer.heard.clear()  # the words are still being made out
        made, room = await begun(recognizer)
        room.who = "A"
        delivering = turn(made)
        first = made.committed
        assert first and made.hearing  # its words are still being made out: not a moment for another's microphone
        room.who = "B"  # (the floor is somebody else's by the time they are)
        recognizer.heard.set()
        await delivering
        assert ("heard", "今日はいい天気だね", "A") in room.got and not made.hearing
        # A's microphone is taken away in the middle of an utterance (muted, gone): what B says is not made part of it.
        made.facing("A")
        made.uttering, made.draft = True, made._draft(AUDIO)
        made.facing("B")
        assert not made.uttering and made.draft is None and not made.hearing
        await made.close()
        await room.talk.close()

    asyncio.run(scenario())


def test_what_is_typed_is_not_lost_when_a_turn_said_takes_its_place(written):
    async def scenario():
        made, room = await begun(Recognizer())
        written["gate"], written["slow"] = asyncio.Event(), asyncio.Event()
        turn(made)
        await asyncio.sleep(0.01)
        typing = asyncio.ensure_future(made.typed("番号は 123", None))  # waits for the end of the reply being written
        await asyncio.sleep(0)
        said = turn(made)
        await asyncio.sleep(0.01)
        written["slow"].set()
        written["gate"].set()
        await asyncio.gather(typing, said)
        assert [one["content"] for one in made.history if one["role"] == "user"] == ["今日はいい天気だね", "番号は 123", "今日はいい天気だね"]
        assert "番号は 123" in written["told"][-1]["content"]  # and the answer to what was said knows of it
        await room.talk.close()
        await made.close()

    asyncio.run(scenario())


def test_what_is_typed_cuts_in_on_the_reply_and_is_answered_without_being_heard(written):
    async def scenario():
        made, room = await begun(Recognizer())
        await turn(made)
        made.played(room.units()[0], False)
        guess = made.draft = made._draft(AUDIO)  # of what is being said just now
        await made.typed("A0042 って何？", None)
        assert made.draft is None
        for _ in range(100):
            await asyncio.sleep(0)
        assert guess.task and guess.task.cancelled()
        assert written["told"][-1]["content"].startswith("A0042 って何？") and written["told"][-2] == {"role": "assistant", "content": "そうだね。"}
        assert room.kinds().count("heard") == 1 and ("interrupted", True) in room.got and len(room.units()) == 4
        assert [said["content"] for said in made.history] == ["今日はいい天気だね", "そうだね。", "A0042 って何？"]
        await made.typed("番号は 123", None)
        await made.typed("どこにある？", None)
        for _ in range(100):
            await asyncio.sleep(0)
        assert "番号は 123\nどこにある？" in written["told"][-1]["content"]  # one after the other, and knowing it
        await room.talk.close()
        await made.close()

    asyncio.run(scenario())
