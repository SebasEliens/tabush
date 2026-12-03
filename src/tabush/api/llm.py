"""Gateway between the web app's "Ask the data" page and the Claude API.

The browser sends Anthropic Messages API requests here with the user's Supabase access
token. The gateway

1. checks the token with Supabase Auth and counts the request against the user's daily
   cap, in one call to the ``consume_llm_request`` database function
   (``supabase/migrations``), which runs as the signed-in user;
2. allows only the configured models and a bounded ``max_tokens``;
3. adds the Anthropic API key, which never reaches the browser, and forwards the request.

    uv run uvicorn tabush.api.llm:app --port 8000

Env: ``ANTHROPIC_API_KEY``, ``SUPABASE_URL``, ``SUPABASE_ANON_KEY`` (the public anon or
publishable key), and optionally ``TABUSH_LLM_DAILY_LIMIT`` (requests per user per day,
default 200), ``TABUSH_LLM_MODELS`` (comma separated), ``TABUSH_LLM_MAX_TOKENS`` and
``TABUSH_ANTHROPIC_URL`` (an Anthropic-compatible endpoint, e.g. a test stub).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

ANTHROPIC_URL = "https://api.anthropic.com"
# Request headers passed on to Anthropic; everything else (cookies, the user's token,
# the browser's placeholder x-api-key) is dropped.
FORWARD_HEADERS = ("anthropic-version", "anthropic-beta", "content-type")
RESPONSE_HEADERS = ("content-type", "request-id", "anthropic-ratelimit-requests-remaining")


@dataclass(frozen=True)
class Settings:
    anthropic_api_key: str
    supabase_url: str
    supabase_anon_key: str
    daily_limit: int = 200
    models: frozenset[str] = field(default_factory=lambda: frozenset({"claude-opus-5-5"}))
    max_tokens: int = 16000
    anthropic_url: str = ANTHROPIC_URL

    @classmethod
    def from_env(cls) -> Settings:
        models = os.environ.get("TABUSH_LLM_MODELS", "claude-opus-5-5")
        return cls(
            anthropic_api_key=os.environ["ANTHROPIC_API_KEY"],
            supabase_url=os.environ["SUPABASE_URL"].rstrip("/"),
            supabase_anon_key=os.environ["SUPABASE_ANON_KEY"],
            daily_limit=int(os.environ.get("TABUSH_LLM_DAILY_LIMIT", "200")),
            models=frozenset(m.strip() for m in models.split(",") if m.strip()),
            max_tokens=int(os.environ.get("TABUSH_LLM_MAX_TOKENS", "16000")),
            anthropic_url=os.environ.get("TABUSH_ANTHROPIC_URL", ANTHROPIC_URL).rstrip("/"),
        )


def error(status: int, kind: str, message: str) -> JSONResponse:
    """An error in the Anthropic API's shape, so the browser SDK shows the message."""
    return JSONResponse({"type": "error", "error": {"type": kind, "message": message}}, status)


def bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    scheme, _, token = auth.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def create_app(settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None):
    app = FastAPI(title="Tabush LLM gateway", docs_url=None, redoc_url=None, openapi_url=None)

    def cfg() -> Settings:
        return settings or Settings.from_env()

    def client(timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, timeout=timeout)

    async def supabase_get_user(s: Settings, token: str) -> bool:
        async with client(10) as c:
            r = await c.get(
                f"{s.supabase_url}/auth/v1/user",
                headers={"apikey": s.supabase_anon_key, "Authorization": f"Bearer {token}"},
            )
        return r.status_code == 200

    async def consume(s: Settings, token: str) -> int | None:
        """Count one request for the token's user; their total today, or None if not signed in."""
        async with client(10) as c:
            r = await c.post(
                f"{s.supabase_url}/rest/v1/rpc/consume_llm_request",
                headers={"apikey": s.supabase_anon_key, "Authorization": f"Bearer {token}"},
                json={},
            )
        if r.status_code != 200:
            return None
        return int(r.json())

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/models")
    async def models(request: Request) -> Response:
        # The page calls this to see whether the assistant is on for this user.
        s = cfg()
        token = bearer(request)
        if not token or not await supabase_get_user(s, token):
            return error(401, "authentication_error", "Sign in to use the assistant.")
        return JSONResponse({"data": [{"type": "model", "id": m} for m in sorted(s.models)]})

    @app.post("/v1/messages")
    async def messages(request: Request) -> Response:
        s = cfg()
        token = bearer(request)
        if not token:
            return error(401, "authentication_error", "Sign in to use the assistant.")
        try:
            body = await request.json()
        except ValueError:
            return error(400, "invalid_request_error", "The request body is not JSON.")
        if not isinstance(body, dict):
            return error(400, "invalid_request_error", "The request body must be a JSON object.")
        if body.get("model") not in s.models:
            return error(400, "invalid_request_error", f"Model not allowed: {body.get('model')}")
        if body.get("stream"):
            return error(400, "invalid_request_error", "Streaming is not supported here.")
        if not isinstance(body.get("max_tokens"), int) or body["max_tokens"] > s.max_tokens:
            return error(
                400, "invalid_request_error", f"max_tokens must be at most {s.max_tokens}."
            )

        used = await consume(s, token)
        if used is None:
            return error(401, "authentication_error", "Your session has expired. Sign in again.")
        if used > s.daily_limit:
            return error(
                429,
                "rate_limit_error",
                f"You have used today's {s.daily_limit} assistant requests. "
                "The limit resets at midnight (Brasília time).",
            )

        headers = {k: v for k in FORWARD_HEADERS if (v := request.headers.get(k))}
        headers["x-api-key"] = s.anthropic_api_key
        headers.setdefault("anthropic-version", "2023-06-01")
        async with client(600) as c:
            r = await c.post(
                f"{s.anthropic_url}/v1/messages",
                params=dict(request.query_params),
                headers=headers,
                json=body,
            )
        out = {k: v for k in RESPONSE_HEADERS if (v := r.headers.get(k))}
        return Response(r.content, r.status_code, headers=out)

    return app


app = create_app()
