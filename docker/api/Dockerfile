# syntax=docker/dockerfile:1
# The Tabush API (for now the signed-in Claude gateway, tabush.api.llm). Installs only
# the small "api" dependency group, not the data science stack. Context: the repo root.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONPATH=/app/src
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=ca,required=false \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    if [ -f /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi \
 && uv export --frozen --only-group api --no-hashes -o /tmp/requirements.txt \
 && uv venv /app/.venv && uv pip install --python /app/.venv -r /tmp/requirements.txt
COPY src/tabush/__init__.py src/tabush/
COPY src/tabush/api/ src/tabush/api/
ENV PATH="/app/.venv/bin:$PATH"
RUN useradd --uid 10001 --no-create-home api
USER api
EXPOSE 8000
# "::" listens on IPv6 and IPv4; the Fly private network is IPv6.
CMD ["uvicorn", "tabush.api.llm:app", "--host", "::", "--port", "8000", "--proxy-headers"]
