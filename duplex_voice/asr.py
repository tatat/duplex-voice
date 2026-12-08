"""Whisper (mlx-whisper) in a child process, awaited from the event loop."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading

import numpy as np

DEFAULT_MODEL = "mlx-community/whisper-large-v3-turbo"


class Transcriber:
    """``await transcriber(audio, "ja")`` -> ``{"text", "no_speech", "seconds"}``; one request at a time."""

    def __init__(self, repo: str = DEFAULT_MODEL, sample_rate: int = 24_000):
        self.sample_rate = sample_rate
        self._lock = threading.Lock()
        self._process = subprocess.Popen(
            [sys.executable, "-m", "duplex_voice.asr_worker", repo],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        assert self._process.stdin and self._process.stdout  # both asked for as pipes
        self._stdin, self._stdout = self._process.stdin, self._process.stdout
        if not self._stdout.readline():
            raise RuntimeError("the speech recognizer did not start")
        self._blocking(np.zeros(self.sample_rate, dtype=np.float32), "ja")  # the first request is slow

    def _blocking(self, audio: np.ndarray, language: str | None) -> dict:
        if self.sample_rate != 16_000:
            from scipy.signal import resample_poly

            g = int(np.gcd(16_000, self.sample_rate))
            audio = resample_poly(audio, 16_000 // g, self.sample_rate // g)
        audio = np.ascontiguousarray(audio, dtype="<f4")
        with self._lock:
            header = json.dumps({"samples": len(audio), "language": language}).encode() + b"\n"
            self._stdin.write(header + audio.tobytes())
            self._stdin.flush()
            line = self._stdout.readline()
        if not line:
            raise RuntimeError("the speech recognizer stopped")
        return json.loads(line)

    async def __call__(self, audio: np.ndarray, language: str | None = None) -> dict:
        return await asyncio.get_running_loop().run_in_executor(None, self._blocking, audio, language)

    def close(self) -> None:
        if self._process.poll() is None:
            self._process.terminate()
