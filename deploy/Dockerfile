# The whole app in one container, in the shape Amazon Bedrock AgentCore Runtime asks for
# (arm64, :8080, /ping, /invocations, /ws): the VOICEVOX engine, and this server beside it.
# Build from the project's root:  docker build --platform linux/arm64 -f deploy/Dockerfile -t duplex-voice .
# The page, built from web/ into the package (the same on any machine, so on the one that builds).
FROM --platform=$BUILDPLATFORM node:26-slim AS page
WORKDIR /src/web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN npm ci
COPY web ./
COPY duplex_voice/room.json /src/duplex_voice/room.json
RUN npm run build

FROM voicevox/voicevox_engine:cpu-arm64-0.26.2

# The engine's image has no certificates: nothing in it calls out. This server calls AWS.
# And the model that thinks is told the date: the people who talk to this are in Japan.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates tzdata && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/duplex-voice/.venv UV_PYTHON_INSTALL_DIR=/opt/python UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 \
    PYTHONUNBUFFERED=1 TZ=Asia/Tokyo
WORKDIR /opt/duplex-voice
# What the app needs, before the app: a change to the code then rebuilds only the last layers.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project && rm -rf /root/.cache
COPY duplex_voice ./duplex_voice
COPY --from=page /src/duplex_voice/web ./duplex_voice/web
COPY deploy/entrypoint.sh /duplex-entrypoint.sh

EXPOSE 8080
ENTRYPOINT ["/duplex-entrypoint.sh"]
