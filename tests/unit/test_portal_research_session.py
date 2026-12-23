"""Exercise private browser credentials through the retained portal facade."""

import hashlib
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agent import auth
from agent.portal_owner import portal_scope, retained_owner_middleware
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from portal import retained_owner, retained_proxy
from redis.exceptions import ConnectionError, OutOfMemoryError

from common.portal_owner import (
    BROWSER_SCOPE_PREFIX,
    BROWSER_SUBJECT_HEADER,
    OWNER_TOKEN_HEADER,
    PROXY_TOKEN_HEADER,
    SCOPE_PREFIX,
    SUBJECT_HEADER,
)

_SESSION = "/research/api/session"
_WORKSPACE = "/research/api/workspace"
_ORIGIN = {"Origin": "https://portal.test", "Sec-Fetch-Site": "same-origin"}
_COOKIE = "__Host-groktocrawl-research"


def _client():
    app = FastAPI()
    app.include_router(retained_proxy.build_retained_router("http://agent"))
    return TestClient(app, base_url="https://portal.test")


@pytest.fixture
def identity(monkeypatch, tmp_path):
    token = tmp_path / "owner"
    token.write_text("fixture-owner-token-for-agent-bridge")
    monkeypatch.setenv("PORTAL_RESEARCH_OWNER_TOKEN_FILE", str(token))
    monkeypatch.setenv("GROKTOCRAWL_BUNDLED_RESEARCH", "1")
    sessions = {}

    @asynccontextmanager
    async def store():
        async def create(key, value, *, ex, nx):
            assert value == "1"
            assert nx is True
            if key in sessions:
                return None
            sessions[key] = ex
            return True

        async def delete(key):
            return sessions.pop(key, None) is not None

        yield SimpleNamespace(
            set=create,
            delete=delete,
            ttl=AsyncMock(side_effect=lambda key: sessions.get(key, -2)),
        )

    async def forward(method, url, path, headers, params, body):
        return JSONResponse({"subject": headers[BROWSER_SUBJECT_HEADER]})

    upstream = AsyncMock(side_effect=forward)
    monkeypatch.setattr(retained_owner, "_session_store", store)
    monkeypatch.setattr(retained_proxy, "_forward", upstream)
    return sessions, upstream, token.read_text()


def test_browser_sessions_are_private_and_survive_portal_restart(identity):
    sessions, upstream, token = identity
    alice = _client()
    bob = _client()
    assert alice.get(_WORKSPACE).status_code == 401
    assert alice.get(_SESSION).status_code == 401
    assert not sessions
    upstream.assert_not_awaited()

    setup = alice.post(_SESSION, headers=_ORIGIN)
    assert setup.status_code == 200
    assert setup.json() == {"mode": "browser", "expires_in_seconds": 90 * 86400}
    assert setup.headers["cache-control"] == "private, no-store"
    assert {"HttpOnly", "Secure", "SameSite=strict", "Path=/"} <= {
        item.strip() for item in setup.headers["set-cookie"].split(";")
    }
    credential = alice.cookies[_COOKIE]
    assert credential not in setup.text and token not in setup.text
    assert bob.post(_SESSION, headers=_ORIGIN).status_code == 200

    a = alice.get(_WORKSPACE, headers={"Authorization": "Bearer browser-input"})
    b = bob.get(_WORKSPACE)
    subject = hashlib.sha256(credential.encode()).hexdigest()
    assert a.json() == {"subject": subject}
    assert b.json()["subject"] != subject
    assert set(upstream.await_args.args[3]) == {
        BROWSER_SUBJECT_HEADER,
        OWNER_TOKEN_HEADER,
    }
    assert all(credential not in key for key in sessions)

    restarted = _client()
    restarted.cookies.set(_COOKIE, credential)
    assert restarted.get(_WORKSPACE).json() == a.json()
    assert restarted.post(_SESSION, headers=_ORIGIN).status_code == 200
    assert "set-cookie" not in restarted.post(_SESSION, headers=_ORIGIN).headers


def test_browser_session_uses_only_configured_server_api_key(
    identity, monkeypatch, tmp_path
):
    _, upstream, owner_token = identity
    client = _client()
    assert client.post(_SESSION, headers=_ORIGIN).status_code == 200
    path = tmp_path / "agent-key"
    monkeypatch.setenv("PORTAL_AGENT_API_KEY_FILE", str(path))
    assert client.get(_WORKSPACE).status_code == 503
    path.write_text(owner_token)
    assert client.get(_WORKSPACE).status_code == 503
    upstream.assert_not_awaited()

    path.write_text("fixture-general-api-key\n")
    result = client.get(_WORKSPACE, headers={"Authorization": "Bearer browser-input"})
    assert result.status_code == 200
    assert (
        upstream.await_args.args[3]["Authorization"] == "Bearer fixture-general-api-key"
    )
    assert "fixture-general-api-key" not in result.text


def test_browser_rejects_csrf_and_forgery_and_revokes_without_owner_fallback(identity):
    sessions, upstream, token = identity
    client = _client()
    for headers in (
        {},
        {"Origin": "https://other.test"},
        {**_ORIGIN, "Sec-Fetch-Site": "same-site"},
        [("Origin", "https://portal.test"), ("Origin", "https://portal.test")],
    ):
        assert client.post(_SESSION, headers=headers).status_code == 403
    assert not sessions
    assert client.post(_SESSION, headers=_ORIGIN).status_code == 200
    credential = client.cookies[_COOKIE]
    for headers in (
        {SUBJECT_HEADER: "forged"},
        {PROXY_TOKEN_HEADER: "forged"},
        {OWNER_TOKEN_HEADER: token},
        {BROWSER_SUBJECT_HEADER: "a" * 64},
        {"Cookie": f"{_COOKIE}={credential}; {_COOKIE}={credential}"},
    ):
        assert client.get(_WORKSPACE, headers=headers).status_code in {401, 403}
    assert (
        client.delete(
            "/research/api/research/root", headers={"Origin": "https://other.test"}
        ).status_code
        == 403
    )
    upstream.assert_not_awaited()
    assert client.delete(_SESSION, headers={}).status_code == 403
    assert client.delete(_SESSION, headers=_ORIGIN).status_code == 204
    assert not sessions

    stale = _client()
    stale.cookies.set(_COOKIE, credential, domain="portal.test")
    assert stale.get(_WORKSPACE).status_code == 401
    failed_setup = stale.post(_SESSION, headers=_ORIGIN)
    assert failed_setup.status_code == 401
    assert "Max-Age=0" in failed_setup.headers["set-cookie"]
    assert not sessions


def test_proxy_configuration_takes_precedence_and_uses_original_subject(
    identity, monkeypatch, tmp_path
):
    sessions, upstream, owner_token = identity
    client = _client()
    assert client.post(_SESSION, headers=_ORIGIN).status_code == 200
    proxy_token = "fixture-token-for-authenticating-proxy"
    proxy = tmp_path / "proxy"
    proxy.write_text(proxy_token)
    monkeypatch.setenv("PORTAL_RESEARCH_PROXY_TOKEN_FILE", str(proxy))
    monkeypatch.setenv("PORTAL_PUBLIC_ORIGIN", "https://portal.test")
    upstream.side_effect = None
    upstream.return_value = JSONResponse({"items": []})
    proof = {SUBJECT_HEADER: "issuer:original-user", PROXY_TOKEN_HEADER: proxy_token}
    assert client.get(_SESSION, headers=proof).json() == {
        "mode": "proxy",
        "expires_in_seconds": None,
    }
    assert client.get(_WORKSPACE).status_code == 403
    assert (
        client.get(
            _WORKSPACE, headers={**proof, PROXY_TOKEN_HEADER: "wrong"}
        ).status_code
        == 403
    )
    upstream.assert_not_awaited()
    assert client.get(_WORKSPACE, headers=proof).status_code == 200
    assert upstream.await_args.args[3] == {
        OWNER_TOKEN_HEADER: owner_token,
        SUBJECT_HEADER: "issuer:original-user",
    }
    assert client.delete(_SESSION, headers={**proof, **_ORIGIN}).status_code == 409
    proxy.unlink()
    assert client.get(_WORKSPACE, headers=proof).status_code == 503
    assert client.get(_WORKSPACE).status_code == 503
    assert len(sessions) == 1
    assert upstream.await_count == 1


def test_session_storage_failure_is_not_an_anonymous_session(monkeypatch):
    def offline(*args, **kwargs):
        raise ConnectionError("sensitive storage endpoint")

    monkeypatch.setenv("GROKTOCRAWL_BUNDLED_RESEARCH", "1")
    monkeypatch.setattr(
        retained_owner,
        "read_secret",
        lambda *a, **kw: "fixture-owner-token-for-agent-bridge",
    )
    monkeypatch.setattr(retained_owner.Redis, "from_url", offline)
    response = _client().post(_SESSION, headers=_ORIGIN)
    assert response.status_code == 503
    assert "set-cookie" not in response.headers
    assert "sensitive storage endpoint" not in response.text


def test_session_store_capacity_refuses_creation_and_keeps_existing_owner(
    monkeypatch,
):
    ttl_seconds = 90 * 86400
    session_store = SimpleNamespace(
        set=AsyncMock(side_effect=[True, OutOfMemoryError("fixture store marker")]),
        ttl=AsyncMock(return_value=ttl_seconds),
        delete=AsyncMock(return_value=1),
    )

    @asynccontextmanager
    async def connection(*args, **kwargs):
        yield session_store

    monkeypatch.setenv("GROKTOCRAWL_BUNDLED_RESEARCH", "1")
    monkeypatch.setattr(
        retained_owner, "read_secret", lambda *a, **kw: "fixture-owner-for-agent-bridge"
    )
    monkeypatch.setattr(retained_owner.Redis, "from_url", connection)

    existing = _client()
    assert existing.post(_SESSION, headers=_ORIGIN).json() == {
        "mode": "browser",
        "expires_in_seconds": ttl_seconds,
    }
    response = _client().post(_SESSION, headers=_ORIGIN)
    assert response.status_code == 503
    assert response.json() == {
        "detail": "Private browser session storage is at capacity"
    }
    assert response.headers["cache-control"] == "private, no-store"
    assert "set-cookie" not in response.headers
    assert existing.get(_SESSION).json() == {
        "mode": "browser",
        "expires_in_seconds": ttl_seconds,
    }
    resumed = existing.post(_SESSION, headers=_ORIGIN)
    assert resumed.status_code == 200
    assert "set-cookie" not in resumed.headers
    assert existing.delete(_SESSION, headers=_ORIGIN).status_code == 204
    assert session_store.set.await_count == 2
    session_store.delete.assert_awaited_once_with(
        session_store.set.await_args_list[0].args[0]
    )
    assert all(
        call.kwargs == {"ex": ttl_seconds, "nx": True}
        for call in session_store.set.await_args_list
    )


@pytest.mark.parametrize("api_key", ["", "fixture-legacy-api-key"])
def test_backend_delegation_is_constrained_and_distinct_from_proxy_owners(
    identity, monkeypatch, api_key
):
    _, _, token = identity
    monkeypatch.setattr(auth, "AUTH_ENABLED", bool(api_key))
    monkeypatch.setattr(auth, "API_KEY", api_key)
    backend = FastAPI(dependencies=[Depends(auth.verify_api_key)])
    backend.middleware("http")(retained_owner_middleware)
    workspace = "/experimental/research/v1/workspace"
    runs = "/experimental/research/v1/runs"
    admissions = []

    @backend.get(workspace)
    @backend.get("/v2/activity")
    def view(request: Request):
        return {"scope": portal_scope(request)}

    @backend.post(runs)
    def admit(request: Request):
        admissions.append(portal_scope(request))
        return {"scope": admissions[-1]}

    digest = "a" * 64
    client = TestClient(backend)
    browser_owner = {BROWSER_SUBJECT_HEADER: digest, OWNER_TOKEN_HEADER: token}
    proxy_owner = {SUBJECT_HEADER: digest, OWNER_TOKEN_HEADER: token}
    caller = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    if api_key:
        for owner in (browser_owner, proxy_owner):
            assert client.get(workspace, headers=owner).status_code == 403
            assert client.post(runs, headers=owner).status_code == 403
            wrong_key = {**owner, "Authorization": "Bearer wrong-api-key"}
            assert client.post(runs, headers=wrong_key).status_code == 403
        assert admissions == []
    delegated = browser_owner | caller
    assert client.get(workspace, headers=delegated).json() == {
        "scope": BROWSER_SCOPE_PREFIX + digest
    }
    proxy = proxy_owner | caller
    assert client.get(workspace, headers=proxy).json() == {
        "scope": SCOPE_PREFIX + hashlib.sha256(digest.encode()).hexdigest()
    }
    assert client.get("/v2/activity", headers=delegated).status_code == 404
    assert client.post(workspace, headers=delegated).status_code == 404
    assert (
        client.get(workspace, headers={BROWSER_SUBJECT_HEADER: digest}).status_code
        == 403
    )
    assert client.get(workspace, headers={**delegated, **proxy}).status_code == 403
    assert client.post(runs, headers=delegated).json() == {
        "scope": BROWSER_SCOPE_PREFIX + digest
    }
    assert client.get("/v2/activity", headers=caller).json() == {"scope": None}
    monkeypatch.setenv("FEATURE_PORTAL_RETAINED_RESEARCH_OWNERS", "false")
    assert client.get(workspace, headers=delegated).status_code == 404
