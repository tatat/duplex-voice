"""Telling the user's short sounds from what is meant for the model."""

from __future__ import annotations

import numpy as np


def is_loud(frame: bytes) -> bool:
    """Whether a frame of a microphone has a voice in it."""
    samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
    return len(samples) > 0 and float(np.sqrt(np.mean(samples * samples))) > Asides.LOUD


class Asides:
    """Tells the user's short sounds, while the voice is playing, from what is meant to cut in on it.

    The model takes any sound for an interruption: an "うん" in the middle of an answer and it stops, and the rest of
    the answer is gone from its side. It is given every sound all the same; what it had begun to say is played to the
    end over a short one, and put down only for a sound that has lasted long enough to be meant (``meant``).
    """

    MEANT = 0.7  # seconds of voice after which a sound is an interruption
    OVER = 0.4  # seconds of quiet that end a sound
    LOUD = 0.012 * 32768  # RMS of a frame with a voice in it

    def __init__(self) -> None:
        self.sounding = False  # a sound has begun while the voice was playing, and is not yet either
        self.voiced = self.quiet = 0.0
        self.through = False  # an interruption is going on
        self.meant = False  # ... and has just begun (for whoever asks to put the voice down)

    def feed(self, frame: bytes, playing: bool) -> None:
        """One frame of the microphone."""
        samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
        loud = len(samples) > 0 and float(np.sqrt(np.mean(samples * samples))) > self.LOUD
        seconds = len(samples) / 24000
        if self.through:
            self.quiet = 0.0 if loud else self.quiet + seconds
            self.through = self.quiet < self.OVER
            return
        if not self.sounding:
            if playing and loud:
                self.sounding, self.voiced, self.quiet = True, seconds, 0.0
            return
        if loud:
            self.voiced, self.quiet = self.voiced + seconds, 0.0
        else:
            self.quiet += seconds
        if self.voiced >= self.MEANT:
            self.sounding, self.through, self.quiet, self.meant = False, True, 0.0, True
        elif self.quiet >= self.OVER:
            print(f"  (an aside of {self.voiced:.1f} s)", flush=True)
            self.sounding = False
