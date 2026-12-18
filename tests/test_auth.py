import asyncio
import base64
import hashlib
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from app import server
from app.auth import MAX_FAILURES
from app.config import settings
from app.store import Store, check_password, hash_password, validate_username

REDIRECT: str = "http://localhost:9999/callback"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def test_password_hash() -> None:
    stored: str = hash_password("correct horse battery")
    assert check_password("correct horse battery", stored)
    assert not check_password("wrong", stored)


def test_username_must_match_fully() -> None:
    with pytest.raises(ValueError):
        validate_username("ann\n")


def test_token_pair_dies_together(tmp_path: Path) -> None:
    store: Store = Store(tmp_path / "users.db")
    store.put_token("acc", "access", "ann", "c", "{}", None, pair="ref")
    store.put_token("ref", "refresh", "ann", "c", "{}", None, pair="acc")
    assert store.delete_token("ref")
    assert store.get_token("acc", "access") is None
    assert not store.delete_token("ref")


async def sign_in(http: httpx2.AsyncClient, username: str, password: str) -> tuple[str, str, httpx2.Response]:
    client: dict[str, Any] = (await http.post("/register", json={
        "redirect_uris": [REDIRECT], "client_name": "Test <client>", "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})).json()
    verifier: str = secrets.token_urlsafe(48)
    challenge: str = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    authorize: httpx2.Response = await http.get("/authorize", params={
        "client_id": client["client_id"], "redirect_uri": REDIRECT, "response_type": "code", "state": "st",
        "code_challenge": challenge, "code_challenge_method": "S256"})
    assert authorize.status_code in (302, 307), authorize.text
    login_url: str = authorize.headers["location"]
    txn: str = parse_qs(urlsplit(login_url).query)["txn"][0]
    page: httpx2.Response = await http.get(login_url)
    assert "Test &lt;client&gt;" in page.text and page.headers["x-frame-options"] == "DENY"
    result: httpx2.Response = await http.post("/login", data={"txn": txn, "username": username, "password": password})
    return client["client_id"], verifier, result


@pytest.mark.anyio
async def test_oauth_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    Store(settings.db_path).set_user("ann", "a long enough password")
    app: Any = server.build().http_app(path="/mcp")
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as http:
            assert (await http.post("/mcp", json={})).status_code == 401

            _, _, wrong = await sign_in(http, "ann", "nope")
            assert wrong.status_code == 200 and "Wrong username or password" in wrong.text

            client_id, verifier, ok = await sign_in(http, "ann", "a long enough password")
            assert ok.status_code == 303
            query: dict[str, list[str]] = parse_qs(urlsplit(ok.headers["location"]).query)
            assert query["state"] == ["st"]
            token_request: dict[str, str] = {"grant_type": "authorization_code", "code": query["code"][0],
                                             "redirect_uri": REDIRECT, "client_id": client_id,
                                             "code_verifier": verifier}
            tokens: dict[str, Any] = (await http.post("/token", data=token_request)).json()
            assert "access_token" in tokens, tokens
            reuse: httpx2.Response = await http.post("/token", data=token_request)
            assert reuse.status_code in (400, 401) and "access_token" not in reuse.json()  # code is single-use

            headers: dict[str, str] = {"Authorization": f"Bearer {tokens['access_token']}",
                                       "Accept": "application/json, text/event-stream"}
            init: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
            assert (await http.post("/mcp", json=init, headers=headers)).status_code == 200

            refreshed: dict[str, Any] = (await http.post("/token", data={
                "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
                "client_id": client_id})).json()
            assert "access_token" in refreshed, refreshed
            assert (await http.post("/mcp", json=init, headers=headers)).status_code == 401  # rotated away

            Store(settings.db_path).revoke_user("ann")
            headers["Authorization"] = f"Bearer {refreshed['access_token']}"
            assert (await http.post("/mcp", json=init, headers=headers)).status_code == 401


@pytest.mark.anyio
async def test_foreign_redirect_uri_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    app: Any = server.build().http_app(path="/mcp")
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as http:
            for uri in ("https://claude.ai@evil.example/cb", "https://evil.example/api/mcp/auth_callback"):
                response: httpx2.Response = await http.post("/register", json={
                    "redirect_uris": [uri], "client_name": "Claude", "token_endpoint_auth_method": "none"})
                assert response.status_code == 400 and response.json()["error"] == "invalid_redirect_uri"


@pytest.mark.anyio
async def test_login_lockout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    Store(settings.db_path).set_user("ann", "a long enough password")
    app: Any = server.build().http_app(path="/mcp")
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as http:
            await asyncio.gather(*(sign_in(http, "ann", "nope") for _ in range(MAX_FAILURES + 5)))  # in parallel
            _, _, locked = await sign_in(http, "ann", "a long enough password")
            assert locked.status_code == 200 and "Too many failed attempts" in locked.text
