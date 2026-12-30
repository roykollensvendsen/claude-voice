"""A one-owner OAuth 2.1 authorization server, so ChatGPT can connect.

The MCP SDK supplies the protocol (registration, PKCE, token endpoint,
metadata); this supplies the decisions. Any client may register, but a client
only gets a code after the owner types the login secret on the consent page.
A client that never signs in is forgotten, and only so many may wait at once.
Access and refresh tokens are stored as SHA-256 hashes; refresh tokens rotate.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import math
import secrets
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from urllib.parse import urlparse

from mcp.server.auth.provider import (
    AccessToken,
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
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .connect import CALLER_HERE, Connect
from .page_secret import PageSecret
from .store import Store

# How long an access token lasts before the client must refresh it. A client that fails to
# refresh gives the connector up, so a bridge on a computer that sleeps sets this longer.
ACCESS_TTL = 3600
MIN_ACCESS_TTL = 60
REFRESH_TTL = 90 * 24 * 3600
CODE_TTL = 300
CONSENT_TTL = 600
MAX_SECRET_ATTEMPTS = 5
# A client may refresh twice at once with the same token (the Claude app's connector does);
# a spent refresh token stays usable this long, so the second refresh is not refused.
REUSE_GRACE = 60
# Wrong secrets counted across every attempt, since anyone can start a new one: five in
# ten minutes lock the sign-in page. A lockout within a day of the last lasts twice as
# long, up to a day, so a script that waits each one out slows to five guesses a day.
MAX_FAILURES = 5
FAILURE_WINDOW = 600.0
FIRST_LOCKOUT = 600.0
MAX_LOCKOUT = 24 * 3600.0
# Anyone may register and start a sign-in, so neither may pile up: a registered client
# is a row on disk, an open sign-in is held in memory until it expires.
UNUSED_CLIENT_TTL = 3600
MAX_UNUSED_CLIENTS = 20
MAX_OPEN_SIGN_INS = 20
SCOPE = "claude"
# A client that cannot refresh its tokens gives the bridge up for good, so every token
# refresh and its outcome is logged: a dropped connector is diagnosed from here.
log = logging.getLogger("claude_voice.oauth")
METADATA_PATH = "/.well-known/oauth-authorization-server"

SCHEMA = """
CREATE TABLE IF NOT EXISTS oauth_clients(client_id TEXT PRIMARY KEY, info TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS oauth_tokens(
  hash TEXT PRIMARY KEY,
  kind TEXT NOT NULL,          -- 'access' | 'refresh'
  client_id TEXT NOT NULL,
  scopes TEXT NOT NULL,
  resource TEXT,
  expires_at REAL NOT NULL,
  family TEXT NOT NULL         -- tokens issued together are revoked together
);
"""
# A client with no tokens has never signed in, or its sign-in has long expired.
UNUSED = "client_id NOT IN (SELECT client_id FROM oauth_tokens)"
FORGET_UNUSED = (
    f"DELETE FROM oauth_clients WHERE {UNUSED} AND COALESCE(json_extract(info, '$.client_id_issued_at'), 0) < ?"
)
COUNT_UNUSED = f"SELECT COUNT(*) FROM oauth_clients WHERE {UNUSED}"
COUNT_SIGNED_IN = "SELECT COUNT(DISTINCT client_id) FROM oauth_tokens WHERE expires_at > ?"
# An app names itself, so its name is logged quoted and cut short, never as it came.
NAME_KEPT = 60


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class _PendingConsent:
    client: OAuthClientInformationFull
    params: AuthorizationParams
    expires_at: float
    attempts: int = 0


class OAuthProvider:
    def consent_secret_ok(self, typed: str) -> bool:
        """Whether the consent form's secret is right: the page secret when the bridge has one."""
        if self.page_secret is not None:
            # RULE: the consent form takes the page secret and refuses the bridges token
            return self.page_secret.matches(typed)
        return hmac.compare_digest(typed.encode(), self.login_secret.encode())

    def __init__(
        self,
        store: Store,
        login_secret: str,
        public_url: str,
        clock: Callable[[], float] = time.time,
        static_token: str | None = None,
        access_ttl: int = ACCESS_TTL,
        page_secret: PageSecret | None = None,
        connect: Connect | None = None,
    ) -> None:
        self.db = store.db
        # The apps that may sign in from outside (ADR-CV-030); for now a refusal is only logged.
        self.connect = connect or Connect()
        self.access_ttl = access_ttl
        self.db.executescript(SCHEMA)
        self.login_secret = login_secret
        # The page's own secret (#623): consent takes it, never the bridge's token.
        self.page_secret = page_secret
        self.public_url = public_url.rstrip("/")
        self.clock = clock
        self.static_token = static_token
        self._consents: dict[str, _PendingConsent] = {}
        self._codes: dict[str, AuthorizationCode] = {}
        self._failures: list[float] = []
        self._locked_until = 0.0
        self._lockout = 0.0

    # -- clients -------------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        row = self.db.execute("SELECT info FROM oauth_clients WHERE client_id=?", (client_id,)).fetchone()
        return OAuthClientInformationFull.model_validate_json(row[0]) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        waiting = self._forget_unused_clients()
        # RULE: registering stops while twenty apps wait to sign in
        if waiting >= MAX_UNUSED_CLIENTS:
            raise RegistrationError(
                "invalid_client_metadata", "Too many apps are waiting to sign in; try again in an hour."
            )
        signed_in = self._signed_in_apps()
        # RULE: a new app that registers while another is signed in is logged
        if signed_in:
            # Report mode for #624: nothing is refused yet, so a sign-up the owner did not
            # start shows here before the bridge ever turns one away.
            log.warning(
                "oauth sign-up while %d app(s) are signed in: %r, returning to %s",
                signed_in,
                (client_info.client_name or "")[:NAME_KEPT],
                ", ".join(sorted({urlparse(str(uri)).netloc for uri in client_info.redirect_uris or []})),
            )
        self._report("registration", client_info, client_info.redirect_uris)
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO oauth_clients VALUES(?,?)",
                (client_info.client_id, client_info.model_dump_json()),
            )

    def _report(self, what: str, client: OAuthClientInformationFull, redirects: Sequence[object] | None) -> None:
        """Log a sign-up or sign-in the list of apps would refuse, and let it through (report mode)."""
        reason = self.connect.refusal([str(uri) for uri in redirects or []], CALLER_HERE.get())
        if reason is not None:
            log.warning(
                "oauth %s would be refused (report only): %r, %s", what, (client.client_name or "")[:NAME_KEPT], reason
            )

    def _signed_in_apps(self) -> int:
        """How many apps hold a sign-in that has not expired."""
        return int(self.db.execute(COUNT_SIGNED_IN, (self.clock(),)).fetchone()[0])

    def _forget_unused_clients(self) -> int:
        """Forget the clients that never signed in within the hour; count those still waiting."""
        with self.db:
            # RULE: an app that never signs in is forgotten after an hour
            self.db.execute(FORGET_UNUSED, (self.clock() - UNUSED_CLIENT_TTL,))
        return int(self.db.execute(COUNT_UNUSED).fetchone()[0])

    # -- authorization -------------------------------------------------------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        self._expire()
        # RULE: a sign-in is refused while twenty are open
        if len(self._consents) >= MAX_OPEN_SIGN_INS:
            raise AuthorizeError("temporarily_unavailable", "Too many sign-ins are open; try again in ten minutes.")
        # RULE: a sign-in returning to an address no longer allowed would be refused
        self._report("sign-in", client, [params.redirect_uri])
        request_id = secrets.token_urlsafe(24)
        self._consents[request_id] = _PendingConsent(client, params, self.clock() + CONSENT_TTL)
        return f"{self.public_url}/oauth/consent?request={request_id}"

    def _expire(self) -> None:
        now = self.clock()
        for key in [k for k, c in self._consents.items() if c.expires_at < now]:
            del self._consents[key]
        for key in [k for k, c in self._codes.items() if c.expires_at < now]:
            del self._codes[key]

    def _count_wrong_secret(self, pending: _PendingConsent, now: float) -> int:
        """Count a wrong secret against this attempt and every attempt; return the tries left."""
        pending.attempts += 1
        self._failures = [t for t in self._failures if now - t < FAILURE_WINDOW] + [now]
        left = min(MAX_SECRET_ATTEMPTS - pending.attempts, MAX_FAILURES - len(self._failures))
        # RULE: a new sign-in attempt does not reset the count of wrong secrets
        if len(self._failures) >= MAX_FAILURES:
            self._lock_out(now)
        return left

    def _lock_out(self, now: float) -> None:
        """Refuse every secret for a while: ten minutes, doubled while lockouts keep coming."""
        lockout = FIRST_LOCKOUT
        # RULE: a day without a lockout starts the doubling over
        if now - self._locked_until < MAX_LOCKOUT:
            # RULE: a lockout soon after another lasts twice as long
            lockout = max(lockout, 2 * self._lockout)
        # RULE: no lockout lasts longer than a day
        self._lockout = min(lockout, MAX_LOCKOUT)
        self._locked_until = now + self._lockout
        self._failures.clear()

    async def consent_page(self, request: Request) -> Response:
        self._expire()
        pending = self._consents.get(request.query_params.get("request", ""))
        if pending is None:
            return HTMLResponse(_page("This sign-in request has expired. Start again."), 400)
        return HTMLResponse(_consent_form(request.query_params["request"], pending))

    async def consent_submit(self, request: Request) -> Response:
        self._expire()
        form = await request.form()
        request_id = str(form.get("request", ""))
        pending = self._consents.get(request_id)
        if pending is None or pending.attempts >= MAX_SECRET_ATTEMPTS:
            self._consents.pop(request_id, None)
            return HTMLResponse(_page("This sign-in request is no longer valid."), 400)

        params = pending.params
        if form.get("action") == "deny":
            del self._consents[request_id]
            return RedirectResponse(
                construct_redirect_uri(str(params.redirect_uri), error="access_denied", state=params.state),
                302,
            )

        now = self.clock()
        if now < self._locked_until:
            wait = _how_long(self._locked_until - now)
            return HTMLResponse(_page(f"Too many wrong tries. Wait {wait} and start again."), 429)

        if not self.consent_secret_ok(str(form.get("secret", ""))):
            left = self._count_wrong_secret(pending, now)
            return HTMLResponse(_consent_form(request_id, pending, error=f"Wrong secret. {left} tries left."), 401)

        del self._consents[request_id]
        code = secrets.token_urlsafe(32)
        self._codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or [SCOPE],
            expires_at=self.clock() + CODE_TTL,
            client_id=pending.client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            subject="owner",
        )
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state), 302)

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        self._expire()
        code = self._codes.get(authorization_code)
        if code is None or code.client_id != client.client_id:
            return None
        return code

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if self._codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "authorization code already used")
        log.info("oauth sign-in: tokens issued to client %s", client.client_id[:8])
        return await self.issue_tokens(client.client_id, authorization_code.scopes, authorization_code.resource)

    # -- tokens --------------------------------------------------------------

    async def issue_tokens(
        self, client_id: str, scopes: list[str], resource: str | None, family: str | None = None
    ) -> OAuthToken:
        now = self.clock()
        family = family or secrets.token_hex(8)
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        rows = [
            (
                _hash(access),
                "access",
                client_id,
                json.dumps(scopes),
                resource,
                now + self.access_ttl,
                family,
            ),
            (
                _hash(refresh),
                "refresh",
                client_id,
                json.dumps(scopes),
                resource,
                now + REFRESH_TTL,
                family,
            ),
        ]
        with self.db:
            self.db.execute("DELETE FROM oauth_tokens WHERE expires_at < ?", (now,))
            self.db.executemany("INSERT INTO oauth_tokens VALUES(?,?,?,?,?,?,?)", rows)
        return OAuthToken(
            access_token=access,
            expires_in=self.access_ttl,
            refresh_token=refresh,
            scope=" ".join(scopes) or None,
        )

    def _load(self, token: str, kind: str):
        row = self.db.execute(
            "SELECT client_id, scopes, resource, expires_at, family FROM oauth_tokens WHERE hash=? AND kind=?",
            (_hash(token), kind),
        ).fetchone()
        if row is None or row[3] < self.clock():
            return None
        return row

    async def load_access_token(self, token: str) -> AccessToken | None:
        if self.static_token and hmac.compare_digest(token.encode(), self.static_token.encode()):
            return AccessToken(token=token, client_id="static-token", scopes=[SCOPE], subject="owner")
        row = self._load(token, "access")
        if row is None:
            log.info("oauth access refused: unknown or expired access token")
            return None
        client_id, scopes, resource, expires_at, _ = row
        return AccessToken(
            token=token,
            client_id=client_id,
            scopes=json.loads(scopes),
            expires_at=int(expires_at),
            resource=resource,
            subject="owner",
        )

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        row = self._load(refresh_token, "refresh")
        if row is None or row[0] != client.client_id:
            log.info("oauth refresh refused for client %s: unknown, spent or expired token", client.client_id[:8])
            return None
        client_id, scopes, resource, expires_at, _ = row
        return RefreshToken(
            token=refresh_token,
            client_id=client_id,
            scopes=json.loads(scopes),
            expires_at=int(expires_at),
            resource=resource,
            subject="owner",
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        row = self._load(refresh_token.token, "refresh")
        family = row[4] if row else None
        with self.db:
            # Rotation: the presented refresh token is spent, after a short grace.
            # RULE: a refresh token stays usable for a minute after it is spent
            self.db.execute(
                "UPDATE oauth_tokens SET expires_at = MIN(expires_at, ?) WHERE hash=?",
                (self.clock() + REUSE_GRACE, _hash(refresh_token.token)),
            )
        log.info("oauth refresh ok for client %s (family %s)", client.client_id[:8], (family or "")[:6])
        return await self.issue_tokens(client.client_id, scopes or refresh_token.scopes, refresh_token.resource, family)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        row = self.db.execute("SELECT family FROM oauth_tokens WHERE hash=?", (_hash(token.token),)).fetchone()
        if row:
            with self.db:
                self.db.execute("DELETE FROM oauth_tokens WHERE family=?", (row[0],))

    async def exchange_identity_assertion(self, *args, **kwargs):  # pragma: no cover
        raise NotImplementedError


class PublicClientMetadata:
    """Advertise `none` (PKCE-only public clients) in the server metadata.

    The SDK registers such clients fine but lists only secret-based methods,
    which can make a client like ChatGPT give up before registering.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != METADATA_PATH:
            await self.app(scope, receive, send)
            return
        start: Message = {}
        body = b""

        async def capture(message: Message) -> None:
            nonlocal start, body
            if message["type"] == "http.response.start":
                start = message
            else:
                body += message.get("body", b"")

        await self.app(scope, receive, capture)
        if start.get("status") == 200:
            meta = json.loads(body)
            methods = meta.setdefault("token_endpoint_auth_methods_supported", [])
            if "none" not in methods:
                methods.append("none")
            body = json.dumps(meta).encode()
            headers = [(k, v) for k, v in start["headers"] if k.lower() != b"content-length"]
            start = {**start, "headers": [*headers, (b"content-length", str(len(body)).encode())]}
        await send(start)
        await send({"type": "http.response.body", "body": body})


def _how_long(seconds: float) -> str:
    """A wait in words, rounded up: "1 minute", "20 minutes", "24 hours"."""
    minutes = math.ceil(seconds / 60)
    if minutes >= 120:
        return f"{math.ceil(minutes / 60)} hours"
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


def _page(body: str) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>claude-voice sign-in</title>"
        "<style>body{font:16px system-ui;max-width:28rem;margin:2rem auto;padding:0 1rem}"
        "input,button{font:inherit;padding:.6rem;width:100%;box-sizing:border-box;margin:.3rem 0}"
        ".err{color:#b00}</style></head><body>" + body + "</body></html>"
    )


def _consent_form(request_id: str, pending: _PendingConsent, error: str | None = None) -> str:
    name = html.escape(pending.client.client_name or pending.client.client_id or "unknown client")
    host = html.escape(urlparse(str(pending.params.redirect_uri)).hostname or "")
    err = f"<p class='err'>{html.escape(error)}</p>" if error else ""
    rid = html.escape(request_id)
    return _page(
        f"<h1>Allow {name}?</h1>"
        f"<p>It wants to control Claude Code on this machine and will return to <b>{host}</b>.</p>"
        f"{err}<form method='post' action='/oauth/consent'>"
        f"<input type='hidden' name='request' value='{rid}'>"
        "<input type='password' name='secret' placeholder='Login secret' autofocus>"
        "<button name='action' value='allow'>Allow</button>"
        "<button name='action' value='deny'>Deny</button></form>"
    )
