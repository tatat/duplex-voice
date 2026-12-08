"""Speech recognition in a process of its own (started by :class:`duplex_voice.asr.Transcriber`).

    python -m duplex_voice.asr_worker <whisper repository>

Requests arrive on stdin as a JSON line ``{"samples": n, "language": "ja"}``
followed by ``n`` float32 samples at 16 kHz; each is answered on stdout with a
JSON line ``{"text": ..., "no_speech": ..., "seconds": ...}``. A process of its
own, so recognition never holds up the server's event loop.
"""

from __future__ import annotations

import json
import sys
import time

import numpy as np


def main() -> None:
    repo = sys.argv[1]
    out, inp = sys.stdout.buffer, sys.stdin.buffer
    sys.stdout = sys.stderr  # nothing but answers may reach the pipe
    import mlx_whisper

    def transcribe(audio: np.ndarray, language: str | None) -> dict:
        return mlx_whisper.transcribe(
            audio,
            path_or_hf_repo=repo,
            language=language,
            temperature=0.0,
            condition_on_previous_text=False,
            verbose=None,
        )

    transcribe(np.zeros(16_000, dtype=np.float32), "en")  # loads the model
    out.write(b'{"ready": true}\n')
    out.flush()
    while True:
        line = inp.readline()
        if not line:
            return
        request = json.loads(line)
        audio = np.frombuffer(inp.read(4 * request["samples"]), dtype="<f4")
        started = time.perf_counter()
        result = transcribe(audio, request.get("language"))
        segments = result.get("segments") or []
        answer = {
            "text": result.get("text", "").strip(),
            "no_speech": min((s.get("no_speech_prob", 0.0) for s in segments), default=1.0),
            "seconds": time.perf_counter() - started,
        }
        out.write(json.dumps(answer, ensure_ascii=False).encode("utf-8") + b"\n")
        out.flush()


if __name__ == "__main__":
    main()
