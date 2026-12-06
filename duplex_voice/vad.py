"""Finds the user's utterances in the microphone stream by level.

Besides the start and the end of an utterance, the endpointer reports every
pause inside it: the conversation uses a pause to work ahead (recognize, ask
the LLM, synthesize) on the guess that the user is done, and throws that work
away if the voice comes back.
"""

from __future__ import annotations

from collections import deque

import numpy as np


class Endpointer:
    """``feed(pcm)`` returns events, in order:

    ``("start", None)``    speech began
    ``("pause", audio)``   ``pause_ms`` of quiet inside it; ``audio`` is the utterance so far
    ``("resume", None)``   the voice came back after a pause
    ``("end", audio)``     ``commit_ms`` of quiet: the utterance is over (``None``: too short to be speech)

    ``commit_ms`` may be changed while an utterance is in progress: it goes
    back to ``default_commit_ms`` when the next one starts.
    """

    WINDOW_MS = 20

    def __init__(
        self,
        sample_rate: int = 24_000,
        threshold: float = 0.01,  # RMS a window needs to count as speech (about -40 dBFS)
        ratio: float = 4.0,  # ... and this many times the noise floor
        start_ms: int = 100,
        pause_ms: int = 160,
        commit_ms: int = 600,
        pre_ms: int = 300,
        min_ms: int = 160,
        max_seconds: float = 30.0,
    ):
        self.sample_rate = sample_rate
        self.window = sample_rate * self.WINDOW_MS // 1000
        self.threshold, self.ratio = threshold, ratio
        self.start_windows = max(1, start_ms // self.WINDOW_MS)
        self.pause_windows = max(1, pause_ms // self.WINDOW_MS)
        self.default_commit_ms = self.commit_ms = commit_ms
        self.min_windows = max(1, min_ms // self.WINDOW_MS)
        self.max_windows = int(max_seconds * 1000 / self.WINDOW_MS)
        self.floor = 0.002
        self.speaking = False
        self.level = 0.0
        self._rest = np.zeros(0, dtype=np.float32)
        self._recent: deque[np.ndarray] = deque(maxlen=max(1, pre_ms // self.WINDOW_MS))
        self._windows: list[np.ndarray] = []
        self._voiced = self._run = self._quiet = 0
        self._paused = False

    @property
    def voiced_seconds(self) -> float:
        """How much of the utterance in progress was voice."""
        return self._voiced * self.WINDOW_MS / 1000 if self.speaking else 0.0

    @property
    def quiet_seconds(self) -> float:
        """How long the utterance in progress has been quiet."""
        return self._quiet * self.WINDOW_MS / 1000 if self.speaking else 0.0

    def snapshot(self) -> np.ndarray:
        """The utterance in progress, so far."""
        return np.concatenate(self._windows) if self._windows else np.zeros(0, dtype=np.float32)

    def feed(self, pcm: np.ndarray) -> list[tuple[str, np.ndarray | None]]:
        events: list[tuple[str, np.ndarray | None]] = []
        x = np.concatenate([self._rest, np.asarray(pcm, dtype=np.float32).reshape(-1)])
        count = len(x) // self.window
        self._rest = x[count * self.window :]
        for window in x[: count * self.window].reshape(count, self.window):
            level = self.level = float(np.sqrt(np.mean(window * window)))
            voiced = level > max(self.threshold, self.ratio * self.floor)
            if not self.speaking:
                # The floor follows quiet windows quickly and loud ones slowly,
                # so steady noise stops counting as speech after a while.
                self.floor += (0.05 if not voiced else 0.002) * (level - self.floor)
                self._run = self._run + 1 if voiced else 0
                self._recent.append(window)
                if self._run >= self.start_windows:
                    self.speaking, self._paused = True, False
                    self.commit_ms = self.default_commit_ms
                    self._windows = list(self._recent)
                    self._voiced, self._quiet = self._run, 0
                    events.append(("start", None))
                continue
            self._windows.append(window)
            self._voiced += voiced
            self._quiet = 0 if voiced else self._quiet + 1
            if voiced and self._paused:
                self._paused = False
                self.commit_ms = self.default_commit_ms
                events.append(("resume", None))
            real = self._voiced >= self.min_windows
            if self._quiet == self.pause_windows and real:
                self._paused = True
                events.append(("pause", np.concatenate(self._windows)))
            if self._quiet * self.WINDOW_MS >= self.commit_ms or len(self._windows) >= self.max_windows:
                events.append(("end", np.concatenate(self._windows) if real else None))
                self.speaking = False
                self._windows, self._run = [], 0
                self._recent.clear()
        return events
