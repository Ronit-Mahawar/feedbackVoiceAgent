# Voice bot image for Pipecat Cloud (decision.md D45).
# The base image runs ./bot.py and calls its bot(); it does not include pipecat-ai itself.
# Build for Pipecat Cloud's arm64 machines:  docker build --platform linux/arm64 -t <you>/feedback-agent:0.1 .
FROM dailyco/pipecat-base:0.4.0-py3.12

ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy

# Dependencies first, from the lock file, so code changes don't reinstall them.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-dev

# Only what the bot runs. No .env (secrets come from the Pipecat Cloud secret set),
# no local databases, no call recordings.
COPY ./bot.py bot.py
COPY ./agent agent
COPY ./extraction extraction
COPY ./db db
COPY ./campaigns.py ./llm_provider.py ./
COPY ./telephony telephony
COPY ./data/customers.json data/customers.json
