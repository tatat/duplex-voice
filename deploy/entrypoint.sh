#!/bin/bash
# The server that the Runtime calls; and, unless VOICEVOX is elsewhere (DUPLEX_TTS_URL), the engine for this container alone.
set -eu
# DUPLEX_ARGS and VOICEVOX_ARGS are flags apart by spaces, and nothing more: no quoting, and (set -f) a * or ? in
# one stays as it is rather than becoming the names of files here.
set -f
if [ -z "${DUPLEX_TTS_URL:-}" ]; then
    # VOICEVOX_ARGS: more flags for the engine (--cpu_num_threads N).
    # What it has to say when it cannot start goes to the log; the line it writes for every request does not.
    gosu user /opt/voicevox_engine/run --host 127.0.0.1 --port 50021 ${VOICEVOX_ARGS:-} > /dev/null &
fi
cd /opt/duplex-voice
# DUPLEX_ARGS: more flags, set on the Runtime (who may call the model in a meeting, and so on).
# DUPLEX_CLAUDE: where Claude is asked, bedrock or anthropic; for anthropic, with no key, by the federation that
# ANTHROPIC_FEDERATION_RULE_ID and the IDs beside it name (deploy/terraform/anthropic.tf).
exec .venv/bin/python -m duplex_voice --runtime --sonic --sonic-voice voicevox --claude "${DUPLEX_CLAUDE:-bedrock}" \
    ${ANTHROPIC_FEDERATION_RULE_ID:+--claude-federation} \
    --aws-region "${AWS_REGION:-ap-northeast-1}" --tts-url "${DUPLEX_TTS_URL:-http://127.0.0.1:50021}" ${DUPLEX_ARGS:-}
