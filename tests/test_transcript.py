"""The transcript: whose turn something heard belongs to, and how turns are shown."""

from types import SimpleNamespace

from duplex_voice import transcript
from duplex_voice.transcript import OPEN, Transcript


def person(id: str, name: str):
    return SimpleNamespace(id=id, name=name)


def make(clocks: dict[str, float] | None = None, turns: list[dict] | None = None) -> tuple[Transcript, dict[str, float]]:
    clocks = clocks if clocks is not None else {}
    return Transcript(lambda who: clocks.get(who, 0.0), [], turns), clocks


def test_a_users_turn_is_gone_on_with_until_something_is_said_back():
    log, _ = make()
    a = person("a", "A")
    first, begun = log.note("user", "こんにちは", a)
    again, begun_again = log.note("user", " 元気？", a)
    assert begun and not begun_again and again is first
    assert first["text"] == first["sonic"] == "こんにちは 元気？"
    assert first["id"] == 1 and first["who"] == "a" and first["name"] == "A" and first["close"] == OPEN


def test_what_is_said_back_closes_the_users_turns_on_their_own_clocks():
    log, clocks = make({"a": 3.0, "b": 7.5})
    a, b = person("a", "A"), person("b", "B")
    one, _ = log.note("user", "ねえ", a)
    two, _ = log.note("user", "うん", b)
    said, begun = log.note("assistant", "はい")
    assert begun and one["close"] == 3.0 and two["close"] == 7.5
    more, begun = log.note("assistant", " どうぞ")
    assert not begun and more is said and said["text"] == "はい どうぞ"
    clocks["a"] = 9.0
    after, begun = log.note("user", "あのね", a)  # a new turn: the earlier one is closed
    assert begun and after is not one and after["id"] == 4


def test_two_people_have_a_turn_each_while_nothing_is_said_back():
    log, _ = make()
    a, b = person("a", "A"), person("b", "B")
    one, _ = log.note("user", "A の話", a)
    two, _ = log.note("user", "B の話", b)
    again, begun = log.note("user", " 続き", a)
    assert again is one and not begun and two["text"] == "B の話"


def test_a_turn_of_nobodys_is_closed_at_nought():
    log, _ = make()
    turn, _ = log.note("user", "だれか")
    log.note("assistant", "はい")
    assert "who" not in turn and turn["close"] == 0.0


def test_the_other_hearing_goes_with_the_turn_it_falls_in():
    log, _ = make({"a": 5.0})
    a = person("a", "A")
    first, _ = log.note("user", "東京の天気は", a)
    log.note("assistant", "調べるね")  # closes the first at 5.0
    second, _ = log.note("user", "大阪は", a)
    turn, begun = log.heard(a, 2.0, "東京の天気は?")
    assert turn is first and not begun and first["heard"] == "東京の天気は?"
    assert first["text"] == "東京の天気は"  # the model's hearing stays what is shown
    turn, _ = log.heard(a, 6.0, "大阪は?")
    assert turn is second


def test_what_only_the_other_ears_heard_gets_a_turn_of_its_own():
    log, _ = make({"a": 5.0})
    a, b = person("a", "A"), person("b", "B")
    log.note("user", "ねえ", a)
    turn, begun = log.heard(b, 1.0, "ちょっと待って")
    assert begun and turn["who"] == "b" and turn["sonic"] == "" and turn["text"] == "ちょっと待って"
    more, begun = log.heard(b, 1.5, "ね")
    assert more is turn and not begun and turn["text"] == "ちょっと待ってね"


def test_closing_the_open_turns_of_one_of_all_but_one_and_at_a_time_given():
    log, _ = make({"a": 4.0, "b": 8.0})
    a, b = person("a", "A"), person("b", "B")
    one, _ = log.note("user", "A", a)
    two, _ = log.note("user", "B", b)
    log.close_open(of="a", at=1.5)
    assert one["close"] == 1.5 and two["close"] == OPEN
    log.close_open(but="a")
    assert two["close"] == 8.0
    log.close_open()  # nothing left open: what is closed stays where it was closed
    assert one["close"] == 1.5 and two["close"] == 8.0


def test_the_last_turn_of_a_users():
    log, _ = make()
    assert log.last_user() is None
    turn, _ = log.note("user", "やあ", person("a", "A"))
    log.note("assistant", "やあ")
    assert log.last_user() is turn


def test_words_not_yet_final_are_added_to_a_copy_only_where_they_fall_in_the_turn():
    log, _ = make({"a": 5.0})
    a = person("a", "A")
    closed, _ = log.note("user", "一つめ", a)
    log.note("assistant", "はい")
    copy = log.with_partials({"a": (6.0, "遅れて")})
    assert copy[0]["heard"] == "" and closed["heard"] == ""  # past where the turn closed: not its words
    open_turn, _ = log.note("user", "二つめ", a)
    copy = log.with_partials({"a": (6.0, "二つ目")})
    assert copy[2]["heard"] == "二つ目" and open_turn["heard"] == ""


def test_both_hearings_are_shown_where_they_differ():
    assert transcript.both({"text": "x", "sonic": "東京 の天気", "heard": "東京の天気。"}) == "東京 の天気"
    assert transcript.both({"text": "x", "sonic": "頭狂の天気", "heard": "東京の天気"}) == "頭狂の天気（別の聞き取り: 東京の天気）"
    assert transcript.both({"text": "x", "sonic": "", "heard": "東京"}) == "東京"
    assert transcript.both({"text": " はい "}) == "はい"


def test_who_said_it_is_shown_only_with_several_in_the_room():
    turn = {"role": "user", "text": "やあ", "sonic": "やあ", "heard": "", "name": "A"}
    assert transcript.spoken(turn, many=True) == "A：やあ"
    assert transcript.spoken(turn, many=False) == "やあ"
    assert transcript.spoken({"role": "assistant", "text": "やあ", "name": "A"}, many=True) == "やあ"


def test_a_name_is_looked_up_without_marks_and_in_hiragana():
    assert transcript.plain("ズンダモン、こんにちは！") == "ずんだもんこんにちは"
    assert transcript.same("そうなんだ。私は青が好きだよ。", "そうなんだ 私は青が好きだよ")


def test_a_new_stream_is_told_the_last_turns_the_users_first():
    turns: list[dict] = [
        {"role": "assistant", "text": "先に"},
        {"role": "user", "text": " やあ ", "name": "A"},
        {"role": "assistant", "text": ""},
        {"role": "assistant", "text": "はい", "asked": [{"question": "q", "answer": "a"}]},
    ]
    assert transcript.history(turns, {}, []) == [
        {"role": "user", "text": "やあ"},
        {"role": "assistant", "text": "はい", "asked": [{"question": "q", "answer": "a"}]},
    ]
    assert transcript.history(turns, {}, [], named=True)[0]["text"] == "A：やあ"
    long = [{"role": "user", "text": str(n)} for n in range(transcript.REMEMBERED + 5)]
    assert len(transcript.history(long, {}, [])) == transcript.REMEMBERED and transcript.history(long, {}, [])[-1]["text"] == str(len(long) - 1)
    # What happened after a turn it is not told is told all the same: with the turn before, or before the first.
    events: dict[int | None, list[str]] = {id(turns[0]): ["a"], id(turns[2]): ["b"], id(long[0]): ["c"], id(long[-1]): ["d"]}
    assert transcript.history(turns, events, ["z"])[0] == {"role": "user", "text": "やあ", "before": ["z", "a"], "events": ["b"]}
    assert transcript.history(long, events, [])[0]["before"] == ["c"] and transcript.history(long, events, [])[-1]["events"] == ["d"]


def test_what_else_happens_is_kept_in_the_same_history_as_the_turns_and_goes_with_the_turn_it_came_after():
    history: list = ["before anything was said"]  # (anything that is not a turn: whoever it happens to puts it there)
    log = Transcript(lambda who: 0.0, history)
    first, _ = log.note("user", "やあ")
    history.append("one")
    second, _ = log.note("assistant", "うん")
    history.extend(f"{k}" for k in range(30))
    log.note("assistant", "そう")  # the same turn goes on
    third, _ = log.note("user", "ねえ")
    assert log.turns == [first, second, third] and history[1] is first  # the turns are those of the one history
    assert log.between() == {None: ["before anything was said"], id(first): ["one"], id(second): [f"{k}" for k in range(30)]}  # all of it
    told = transcript.history(log.turns, {turn: [f"it {entry}" for entry in entries] for turn, entries in log.between().items()}, [])
    assert told[0] == {"role": "user", "text": "やあ", "events": ["it one"]} and "events" not in told[2]
    assert transcript.history(log.turns, {}, ["it began"])[0] == {"role": "user", "text": "やあ", "before": ["it began"]}
    assert transcript.after(told, 0) == ["it one", *(f"it {k}" for k in range(30))]  # until the next of a user's
