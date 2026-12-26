"""Amazon Nova 2.5 Sonic: a speech-to-speech model on Bedrock talks, Claude Opus thinks behind it.

It is the engine of a room's conversation (``sonic.Sonic``, a speaker.py ``Speaker``): it speaks Bedrock's
bidirectional stream (``wire``), and tells the conversation what happens on it. What the model wants looked up
it asks for as a tool call, which Opus answers from the transcript.

Japanese is not on the model's list of languages; it speaks it all the same.
"""

from .wire import MODEL, VOICES, client

__all__ = ["MODEL", "VOICES", "client"]
