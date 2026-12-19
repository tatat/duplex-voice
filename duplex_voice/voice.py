"""What the voice models (GPT-Live, Nova Sonic) are both told: who they are, and how fast to speak."""

from __future__ import annotations

PACES = {
    "normal": "ふつうの速さで話す。",
    "fast": "早口ぎみに、テンポよく話す。間を空けすぎない。",
    "faster": "かなりの早口で、きびきびと話す。間はほとんど空けない。",
}
PERSONA = "あなたは気さくな話し相手です。くだけた口調で話します。"

# What a voice model is told of the chat beside it, which the expert writes in; and of the files in it, where there are any.
CHAT = "\n- 相手の画面には文字のチャットがある。裏の係は、表やコードなど声では伝えにくいものをそこに書くことがある。書いたと伝えられたら、内容を読み上げずに、チャットに書いたと言う。"
FILES = "\n- 相手はチャットにファイルを添付できる。中身を読めるのは裏の係だけ。添付について聞かれたり頼まれたりしたら、自分で答えずに裏の係に聞く。裏の係はファイルを作って添付することもできる。"


def chat(files: bool) -> str:
    return CHAT + (FILES if files else "")
