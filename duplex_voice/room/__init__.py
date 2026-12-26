"""A room's conversation, whichever engine talks in it (speaker.py): its pages, their microphones, and the voice they play."""

from .handler import socket
from .rooms import room_key, room_now

__all__ = ["room_key", "room_now", "socket"]
