"""Amazon Nova 2.5 Sonic: a speech-to-speech model on Bedrock talks, Claude Opus thinks behind it.

The page sends its microphone over a WebSocket and plays what comes back, as
it does for GPT-Live over WebSockets; this module speaks Bedrock's
bidirectional stream on the other side and tells the page what happened in
the events the page already knows. What the model wants looked up it asks for
as a tool call, which Opus answers from the transcript.

Japanese is not on the model's list of languages; it speaks it all the same.
"""

from .handler import routes, socket
from .rooms import room_key, room_now
from .wire import MODEL, VOICES, client

__all__ = ["MODEL", "VOICES", "client", "room_key", "room_now", "routes", "socket"]
