"""Whisper (mlx-whisper) in a child process, awaited from the event loop."""

from __future__ import annotations

import asyncio
import contextlib
import json
import subprocess
import sys

import numpy as np

DEFAULT_MODEL = "mlx-community/whisper-large-v3-turbo"


class Transcriber:
    """``await transcriber(audio, "ja")`` -> ``{"text", "no_speech", "seconds"}``; one request at a time.

    The child is one, for every conversation. A request given up while it waits its turn is never sent; one given up
    while the child is at it is waited out, so that its answer is not taken for the next one's. A child that does not
    answer within ``DEADLINE``, or has ended, is put away, and another is started for the next request.
    """

    DEADLINE = 30.0  # seconds for one utterance: it takes a fraction of one

    def __init__(self, repo: str = DEFAULT_MODEL, sample_rate: int = 24_000, command: list[str] | None = None):
        self.sample_rate = sample_rate
        self._command = command or [sys.executable, "-m", "duplex_voice.asr_worker", repo]
        self._turn = asyncio.Lock()
        self._process: subprocess.Popen | None = None
        self._begin()

    def _begin(self) -> None:
        """A child, ready: its model loaded and its first, slow request behind it. Seconds; not on the event loop."""
        self._process = subprocess.Popen(self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        assert self._process.stdout  # asked for as a pipe
        if not self._process.stdout.readline():
            self._end()
            raise RuntimeError("the speech recognizer did not start")
        self._exchange(self._process, np.zeros(self.sample_rate, dtype=np.float32), "ja")

    def _end(self) -> None:
        """The child is put away, at once: whoever is reading from it reads its end."""
        process, self._process = self._process, None
        if process is None:
            return
        if process.poll() is None:
            process.kill()
        for pipe in (process.stdin, process.stdout):
            with contextlib.suppress(OSError):
                if pipe:
                    pipe.close()
        process.wait()  # killed: it is not long

    def _exchange(self, process: subprocess.Popen, audio: np.ndarray, language: str | None) -> dict:
        if self.sample_rate != 16_000:
            from scipy.signal import resample_poly

            g = int(np.gcd(16_000, self.sample_rate))
            audio = resample_poly(audio, 16_000 // g, self.sample_rate // g)
        audio = np.ascontiguousarray(audio, dtype="<f4")
        assert process.stdin and process.stdout
        try:
            process.stdin.write(json.dumps({"samples": len(audio), "language": language}).encode() + b"\n" + audio.tobytes())
            process.stdin.flush()
            line = process.stdout.readline()
        except (OSError, ValueError) as error:  # its pipes were closed under it
            raise RuntimeError(f"the speech recognizer stopped ({error})") from None
        if not line:
            raise RuntimeError("the speech recognizer stopped")
        return json.loads(line)

    async def __call__(self, audio: np.ndarray, language: str | None = None) -> dict:
        loop = asyncio.get_running_loop()
        async with self._turn:
            if self._process is None or self._process.poll() is not None:
                print("the speech recognizer had stopped: starting another", flush=True)
                self._end()
                await loop.run_in_executor(None, self._begin)
            assert self._process is not None
            job = loop.run_in_executor(None, self._exchange, self._process, audio, language)
            job.add_done_callback(lambda done: done.cancelled() or done.exception())  # looked at, whoever still waits for it
            try:
                return await asyncio.wait_for(asyncio.shield(job), self.DEADLINE)
            except TimeoutError:
                self._end()
                raise RuntimeError(f"the speech recognizer did not answer in {self.DEADLINE:.0f} s") from None
            except asyncio.CancelledError:
                # Given up with the child at it: the turn is kept until its answer has come, and been thrown away.
                try:
                    done, _ = await asyncio.wait([job], timeout=self.DEADLINE)
                except asyncio.CancelledError:
                    done = set()
                if not done:
                    self._end()
                raise

    def close(self) -> None:
        """The server is stopping: the child ends by itself when it is told there is no more, and is made to if it does not."""
        process = self._process
        if process is not None and process.poll() is None and process.stdin:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                process.stdin.close()
                process.wait(2)
        self._end()
