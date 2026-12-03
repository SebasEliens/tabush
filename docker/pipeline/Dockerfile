# syntax=docker/dockerfile:1
# Batch image for ingest and model runs (tabush.ingest.*, tabush.risk.*). Runs as a
# one-off Fly Machine in São Paulo, so Brazil-only sources (CNFP, SIGEF) are reachable
# and data stays in Brazil. Build context: the repository root.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_DEV=1 TABUSH_DATA_DIR=/data
WORKDIR /app
# An optional build secret "ca" adds a corporate/proxy CA certificate, as in docker/db.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=ca,required=false \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi \
 && uv sync --locked --no-install-project
COPY pyproject.toml uv.lock README.md ./
COPY src/ src/
COPY semantic/ semantic/
RUN --mount=type=cache,target=/root/.cache/uv --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi \
 && uv sync --locked \
 && uv tool install awscli
ENV PATH="/app/.venv/bin:/root/.local/bin:$PATH"
COPY docker/pipeline/run.sh /usr/local/bin/tabush-run
ENTRYPOINT ["tabush-run"]
CMD ["python", "-m", "tabush.ingest.car", "--help"]
