#!/bin/bash
# The server that the Runtime calls; and, unless VOICEVOX is elsewhere (DUPLEX_TTS_URL), the engine for this container alone.
set -eu
if [ -z "${DUPLEX_TTS_URL:-}" ]; then
    # VOICEVOX_ARGS: more flags for the engine (--cpu_num_threads N).
    gosu user /opt/voicevox_engine/run --host 127.0.0.1 --port 50021 ${VOICEVOX_ARGS:-} > /dev/null 2>&1 &
fi
cd /opt/duplex-voice
# DUPLEX_ARGS: more flags, set on the Runtime (who may call the model in a meeting, and so on).
# DUPLEX_CLAUDE: where Claude is asked, bedrock or anthropic; for anthropic, ANTHROPIC_KEY_SECRET names the secret with the key.
exec .venv/bin/python -m duplex_voice --runtime --sonic --sonic-voice voicevox --claude "${DUPLEX_CLAUDE:-bedrock}" \
    ${ANTHROPIC_KEY_SECRET:+--anthropic-key-secret "$ANTHROPIC_KEY_SECRET"} \
    --aws-region "${AWS_REGION:-ap-northeast-1}" --tts-url "${DUPLEX_TTS_URL:-http://127.0.0.1:50021}" ${DUPLEX_ARGS:-}
