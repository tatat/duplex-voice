"""Telling the user's short sounds from what is meant for the model."""

from __future__ import annotations

import numpy as np


def is_loud(frame: bytes) -> bool:
    """Whether a frame of a microphone has a voice in it."""
    samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
    return len(samples) > 0 and float(np.sqrt(np.mean(samples * samples))) > Asides.LOUD


class Asides:
    """Keeps the user's short sounds from the model while its voice is playing.

    The model takes any sound for an interruption: an "うん" in the middle of an
    answer and it stops, and the rest of the answer is gone. So while the voice
    plays, a sound from the microphone is held back, and silence sent in its
    place, until it has lasted long enough to be meant (then it is sent after
    all, a little late) or has ended (then it never happened).
    """

    MEANT = 0.7  # seconds of voice after which a sound is an interruption
    OVER = 0.4  # seconds of quiet that end a sound
    LOUD = 0.012 * 32768  # RMS of a frame with a voice in it

    def __init__(self, kept: bool = True) -> None:
        self.kept = kept  # whether what is returned is what the model hears (or this only tells asides from interruptions)
        self.held: list[bytes] = []
        self.voiced = self.quiet = 0.0
        self.through = False  # an interruption is being let through
        self.meant = False  # ... and has just begun to be (for whoever asks to put down)

    def feed(self, frame: bytes, playing: bool) -> list[bytes]:
        """One frame of the microphone in; what the model is to hear instead."""
        samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
        loud = len(samples) > 0 and float(np.sqrt(np.mean(samples * samples))) > self.LOUD
        seconds = len(samples) / 24000
        if self.through:
            self.quiet = 0.0 if loud else self.quiet + seconds
            self.through = self.quiet < self.OVER
            return [frame]
        if not self.held:
            if not (playing and loud):
                return [frame]
            self.held, self.voiced, self.quiet = [frame], seconds, 0.0
            return [bytes(len(frame))]
        self.held.append(frame)
        if loud:
            self.voiced, self.quiet = self.voiced + seconds, 0.0
        else:
            self.quiet += seconds
        if self.voiced >= self.MEANT:
            held, self.held, self.through, self.quiet, self.meant = self.held, [], True, 0.0, True
            return held
        if self.quiet >= self.OVER:
            print(f"  (an aside of {self.voiced:.1f} s{', kept from the model' if self.kept else ''})", flush=True)
            self.held = []
        return [bytes(len(frame))]
