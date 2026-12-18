"""OAuth 2.1 authorization server for MCP clients.

DCR, PKCE and the endpoints come from FastMCP; users sign in with a password on /login.
"""

import asyncio
import html
import secrets
import time
from typing import Any
from urllib.parse import urlsplit

from fastmcp.server.auth import AccessToken, OAuthProvider
from fastmcp.server.auth.auth import ClientRegistrationOptions, RevocationOptions
from fastmcp.server.auth.redirect_validation import validate_redirect_uri
from mcp.server.auth.provider import (
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from app.store import USERNAME_RE, Store, check_password

CODE_TTL: int = 300
LOGIN_TTL: int = 600
ACCESS_TTL: int = 3600
REFRESH_TTL: int = 30 * 86400
MAX_FAILURES: int = 10
LOCKOUT: int = 900
MAX_PENDING: int = 200

_HEADERS: dict[str, str] = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    # No form-action: browsers apply it to the redirect back to the client after the POST.
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
}

_PAGE: str = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in · Telegram MCP</title>
<style>
body {{ font: 16px system-ui, sans-serif; max-width: 22rem; margin: 10vh auto; padding: 0 1rem; color: #222; }}
input, button {{ display: block; width: 100%; box-sizing: border-box; font-size: 16px; padding: .6rem;
  margin: .4rem 0; }}
button {{ cursor: pointer; }} .muted {{ color: #666; font-size: 14px; }} .error {{ color: #b00020; }}
</style></head><body>
<h1>Telegram MCP</h1>
<p><b>{client}</b> asks for access to your Telegram account.<br><span class="muted">It will return to {host}.</span></p>
{error}
<form method="post" action="login">
<input type="hidden" name="txn" value="{txn}">
<input name="username" autocomplete="username" placeholder="Username" required autofocus>
<input name="password" type="password" autocomplete="current-password" placeholder="Password" required>
<button type="submit">Sign in and allow</button>
</form>
<p class="muted">Only sign in if you started this from your own MCP client.</p>
</body></html>"""


class PasswordAuthProvider(OAuthProvider):
    def __init__(self, store: Store, base_url: str, redirect_patterns: list[str]) -> None:
        super().__init__(base_url=base_url, client_registration_options=ClientRegistrationOptions(enabled=True),
                         revocation_options=RevocationOptions(enabled=True))
        self.store: Store = store
        self.redirect_patterns: list[str] = redirect_patterns
        self.hashing: asyncio.Semaphore = asyncio.Semaphore(2)  # scrypt takes ~32 MB per call
        # ponytail: pending logins and lockouts live in memory, a restart only drops sign-ins in progress.
        self.pending: dict[str, tuple[str, AuthorizationParams, float]] = {}
        self.failures: dict[str, list[float]] = {}

    # --- clients ---

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        data: str | None = self.store.get_client(client_id)
        return OAuthClientInformationFull.model_validate_json(data) if data else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if client_info.client_id is None:
            raise ValueError("client_id is required for client registration")
        if not client_info.redirect_uris or not all(self.redirect_allowed(u) for u in client_info.redirect_uris):
            raise RegistrationError(error="invalid_redirect_uri",
                                    error_description="redirect URI is not allowed by this server")
        self.store.put_client(client_info.client_id, client_info.model_dump_json())

    # --- authorization: hand the browser to /login ---

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not self.redirect_allowed(params.redirect_uri):
            raise AuthorizeError(error="invalid_request", error_description="redirect URI is not allowed")
        now: float = time.time()
        self.pending = {k: v for k, v in self.pending.items() if v[2] > now}
        if len(self.pending) >= MAX_PENDING:
            raise AuthorizeError(error="temporarily_unavailable", error_description="too many sign-ins in progress")
        txn: str = secrets.token_urlsafe(32)
        self.pending[txn] = (str(client.client_id), params, now + LOGIN_TTL)
        return f"{str(self.base_url).rstrip('/')}/login?txn={txn}"

    def get_routes(self, mcp_path: str | None = None) -> list[Route]:
        return [*super().get_routes(mcp_path), Route("/login", self.login, methods=["GET", "POST"])]

    def redirect_allowed(self, uri: object) -> bool:
        return validate_redirect_uri(str(uri), self.redirect_patterns)

    def locked(self, username: str) -> bool:
        now: float = time.time()
        recent: list[float] = [t for t in self.failures.pop(username, []) if t > now - LOCKOUT]
        if recent:
            self.failures[username] = recent
        return len(recent) >= MAX_FAILURES

    async def check_login(self, username: str, password: str) -> bool:
        """Password check that counts as a failure until it succeeds, so parallel guesses cannot skip the lockout."""
        attempt: float = time.time()
        self.failures.setdefault(username, []).append(attempt)
        async with self.hashing:
            # Only scrypt runs in a thread: the SQLite connection stays on the event loop.
            ok: bool = await asyncio.to_thread(check_password, password, self.store.password_hash(username))
        if ok:
            self.failures[username].remove(attempt)
        return ok

    async def login(self, request: Request) -> Response:
        form = await request.form() if request.method == "POST" else None
        txn: str = str(form.get("txn", "")) if form else request.query_params.get("txn", "")
        entry: tuple[str, AuthorizationParams, float] | None = self.pending.get(txn)
        if entry is None or entry[2] < time.time():
            return HTMLResponse("Sign-in link expired: start again from your MCP client.", 400, headers=_HEADERS)
        client_id, params, _ = entry
        client: OAuthClientInformationFull | None = await self.get_client(client_id)
        if client is None:
            return HTMLResponse("Unknown client: start again from your MCP client.", 400, headers=_HEADERS)
        error: str = ""
        if form is not None:
            username: str = str(form.get("username", "")).strip().lower()
            password: str = str(form.get("password", ""))
            if not USERNAME_RE.fullmatch(username):
                error = "Wrong username or password."
            elif self.locked(username):
                error = "Too many failed attempts, try again later."
            elif await self.check_login(username, password):
                if self.pending.pop(txn, None) is None:  # a parallel request already used this sign-in
                    return HTMLResponse("Sign-in link already used.", 400, headers=_HEADERS)
                return RedirectResponse(self.issue_code(client_id, params, username), 303, headers=_HEADERS)
            else:
                error = "Wrong username or password."
        target = urlsplit(str(params.redirect_uri))
        host: str = f"{target.hostname}:{target.port}" if target.port else str(target.hostname)
        page: str = _PAGE.format(client=html.escape(client.client_name or client_id), host=html.escape(host),
                                 txn=html.escape(txn),
                                 error=f'<p class="error">{error}</p>' if error else "")
        return HTMLResponse(page, headers=_HEADERS)

    def issue_code(self, client_id: str, params: AuthorizationParams, username: str) -> str:
        code: AuthorizationCode = AuthorizationCode(
            code=secrets.token_urlsafe(32), scopes=params.scopes or [], expires_at=time.time() + CODE_TTL,
            client_id=client_id, code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly, resource=params.resource,
            subject=username)
        data: str = code.model_copy(update={"code": ""}).model_dump_json()
        self.store.put_token(code.code, "code", username, client_id, data, int(code.expires_at))
        return construct_redirect_uri(str(params.redirect_uri), code=code.code, state=params.state)

    # --- tokens ---

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AuthorizationCode | None:
        data: str | None = self.store.get_token(authorization_code, "code")
        code: AuthorizationCode | None = (AuthorizationCode.model_validate_json(data).model_copy(
            update={"code": authorization_code}) if data else None)
        return code if code and code.client_id == client.client_id else None

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        if not self.store.delete_token(authorization_code.code):
            raise TokenError("invalid_grant", "authorization code not found or already used")
        return self.issue_tokens(authorization_code.client_id, authorization_code.scopes,
                                 str(authorization_code.subject), authorization_code.resource)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        data: str | None = self.store.get_token(refresh_token, "refresh")
        token: RefreshToken | None = (RefreshToken.model_validate_json(data).model_copy(
            update={"token": refresh_token}) if data else None)
        return token if token and token.client_id == client.client_id else None

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        if not set(scopes) <= set(refresh_token.scopes):
            raise TokenError("invalid_scope", "requested scopes exceed the granted ones")
        if not self.store.delete_token(refresh_token.token):  # rotation: the old pair dies here
            raise TokenError("invalid_grant", "refresh token not found or already used")
        if not self.store.user_exists(str(refresh_token.subject)):
            raise TokenError("invalid_grant", "user no longer exists")
        return self.issue_tokens(refresh_token.client_id, scopes, str(refresh_token.subject), refresh_token.resource)

    def issue_tokens(self, client_id: str, scopes: list[str], subject: str, resource: str | None) -> OAuthToken:
        access: str = secrets.token_urlsafe(32)
        refresh: str = secrets.token_urlsafe(32)
        now: int = int(time.time())
        common: dict[str, Any] = {"client_id": client_id, "scopes": scopes, "resource": resource,
                                     "subject": subject}
        self.store.put_token(access, "access", subject, client_id,
                             AccessToken(token="", expires_at=now + ACCESS_TTL, **common).model_dump_json(),
                             now + ACCESS_TTL, pair=refresh)
        self.store.put_token(refresh, "refresh", subject, client_id,
                             RefreshToken(token="", expires_at=now + REFRESH_TTL, **common).model_dump_json(),
                             now + REFRESH_TTL, pair=access)
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL, refresh_token=refresh,
                          scope=" ".join(scopes))

    async def load_access_token(self, token: str) -> AccessToken | None:
        data: str | None = self.store.get_token(token, "access")
        return AccessToken.model_validate_json(data).model_copy(update={"token": token}) if data else None

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self.store.delete_token(token.token)
