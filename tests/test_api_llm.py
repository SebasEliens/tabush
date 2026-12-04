"""The Claude gateway: sign-in, daily cap, model and token limits, key handling."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from tabush.api.llm import Settings, create_app

SB = "https://proj.supabase.co"
GOOD = "good-token"
BODY = {
    "model": "claude-opus-5-5",
    "max_tokens": 1000,
    "messages": [{"role": "user", "content": "hi"}],
}


class FakeUpstreams:
    """Supabase Auth, the consume_llm_request RPC and the Anthropic API."""

    def __init__(self) -> None:
        self.used: dict[str, int] = {}
        self.anthropic_requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        url = str(request.url)
        if url == f"{SB}/auth/v1/user":
            assert request.headers["apikey"] == "anon"
            return httpx.Response(200 if token == GOOD else 401, json={})
        if url == f"{SB}/rest/v1/rpc/consume_llm_request":
            if token != GOOD:
                return httpx.Response(401, json={"message": "JWT expired"})
            self.used[token] = self.used.get(token, 0) + 1
            return httpx.Response(200, json=self.used[token])
        if url.startswith("https://api.anthropic.com/v1/messages"):
            self.anthropic_requests.append(request)
            return httpx.Response(
                200, json={"type": "message", "content": []}, headers={"request-id": "r1"}
            )
        raise AssertionError(f"unexpected request {url}")


@pytest.fixture
def upstreams() -> FakeUpstreams:
    return FakeUpstreams()


@pytest.fixture
def client(upstreams: FakeUpstreams) -> TestClient:
    settings = Settings(
        anthropic_api_key="sk-secret", supabase_url=SB, supabase_anon_key="anon", daily_limit=2
    )
    return TestClient(create_app(settings, transport=httpx.MockTransport(upstreams)))


def post(client: TestClient, token: str | None = GOOD, body: dict | None = None) -> httpx.Response:
    headers = {
        "x-api-key": "added-by-proxy",
        "anthropic-version": "2023-06-01",
        "anthropic-beta": "b1",
    }
    if token:
        headers["authorization"] = f"Bearer {token}"
    return client.post("/v1/messages?beta=true", json=body or BODY, headers=headers)


def test_models_needs_sign_in(client: TestClient) -> None:
    assert client.get("/v1/models").status_code == 401
    assert client.get("/v1/models", headers={"authorization": "Bearer bad"}).status_code == 401
    r = client.get("/v1/models", headers={"authorization": f"Bearer {GOOD}"})
    assert r.status_code == 200 and r.json()["data"][0]["id"] == "claude-opus-5-5"


def test_forwards_with_server_key_only(client: TestClient, upstreams: FakeUpstreams) -> None:
    r = post(client)
    assert r.status_code == 200 and r.headers["request-id"] == "r1"
    [sent] = upstreams.anthropic_requests
    assert sent.headers["x-api-key"] == "sk-secret"
    assert "authorization" not in sent.headers  # the user's token stays here
    assert sent.headers["anthropic-beta"] == "b1"
    assert sent.url.params["beta"] == "true"
    assert json.loads(sent.content) == BODY


def test_rejects_without_valid_session(client: TestClient, upstreams: FakeUpstreams) -> None:
    assert post(client, token=None).status_code == 401
    assert post(client, token="expired").status_code == 401
    assert upstreams.anthropic_requests == []


def test_daily_cap(client: TestClient, upstreams: FakeUpstreams) -> None:
    assert [post(client).status_code for _ in range(3)] == [200, 200, 429]
    assert len(upstreams.anthropic_requests) == 2
    assert post(client).json()["error"]["type"] == "rate_limit_error"


@pytest.mark.parametrize(
    "change",
    [{"model": "claude-other"}, {"max_tokens": 64000}, {"max_tokens": "1"}, {"stream": True}],
)
def test_limits_requests(client: TestClient, upstreams: FakeUpstreams, change: dict) -> None:
    r = post(client, body=BODY | change)
    assert r.status_code == 400 and r.json()["error"]["type"] == "invalid_request_error"
    assert upstreams.used == {} and upstreams.anthropic_requests == []
