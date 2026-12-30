"""The event API: what a companion app, such as claude-voice-ui, reads the bridge through.

A few JSON endpoints and one stream of server-sent events, under /api/v1, behind the
bridge's own login: a bearer token (the login secret or an OAuth access token), or a
sign-in cookie for a page the bridge serves itself. docs/event-api.md is the contract.

The bridge's state is handed in as callables, so this module knows nothing about how
sessions are found; the event hub is shared with the request middleware, which
publishes a `focus` event whenever a tool is aimed at a session.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from datetime import UTC, date, datetime, timedelta
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import answers, boxes, calllog, connect, prompts
from .page_secret import LINK_REFUSED, PageSecret, link_number

COOKIE = "cv_ui"
#: The mark a bridge built without a page secret signs in under: a test bridge only.
TOKEN_MARK = "the-bridges-token"
SIGN_IN_SECONDS = 30 * 24 * 3600
MAX_FAILURES = 5
FAILURE_WINDOW = 600.0
KEEP_ALIVE_SECONDS = 15.0
NEWS_SECONDS = 2.0
#: What a choice of session with no session named is told: how to ask, and how to clear instead.
NO_SESSION_NAMED = 'send {"session": "<id or name>"}; DELETE clears the choice'
RECHECK = 5.0  # seconds a waiting prompt waits before it asks again whether the owner is away

# Tools that talk to a session, by its `session`, `session_id` or `name` argument: they
# put it in focus, the session the voice is talking to now.
TALK_TOOLS = {
    "ask_active_session",
    "message_active_session",
    "send_task",
    "cancel",
    "stop_active_session",
    "rename_session",
}
# Tools that only look at a session: a quieter `peek`, so a look never reads as talking.
LOOK_TOOLS = {"read_session_output", "search_session_history", "digest_session", "side_question", "session_recap"}
SESSION_TOOLS = TALK_TOOLS | LOOK_TOOLS


TAILNET = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
PRIVATE_PATHS = ("/api/", "/ui")


def caller_address(scope: Scope) -> str:
    """Where a request really comes from. Tailscale, for Funnel and for the tailnet port
    alike, connects from this computer and adds the caller to X-Forwarded-For; anything a
    caller wrote there itself comes before that, so only the last entry counts. A request
    from another machine is that machine's: whatever reaches the bridge directly could write
    X-Forwarded-For itself, and pass for this computer or the tailnet."""
    peer = str((scope.get("client") or ("", 0))[0])
    # RULE: another machine cannot claim to be here or on the tailnet
    if not _loopback(peer):
        return peer
    for name, value in scope.get("headers") or []:
        if name == b"x-forwarded-for":
            last = value.decode("latin-1").split(",")[-1].strip()
            if last:
                return last
    return peer


def _ip(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """`address` as an IP address, an IPv4 one mapped into IPv6 by its IPv4 form, or None. A
    dual-stack listener hands IPv4 calls over mapped, as ::ffff:127.0.0.1; older Python releases
    do not count that as loopback, and none places a mapped tailnet address in the tailnet."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return None
    # RULE: an IPv4 address mapped into IPv6 is judged by its IPv4 form
    return ip.ipv4_mapped or ip if isinstance(ip, ipaddress.IPv6Address) else ip


def from_tailnet_or_here(address: str) -> bool:
    ip = _ip(address)
    return ip is not None and (ip.is_loopback or any(ip in net for net in TAILNET))


class TailnetOnly:
    """Refuses the event API and the companion app's files to anyone but this computer and
    the tailnet, so they cannot be reached through Funnel; everything else passes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = str(scope.get("path", ""))
        # RULE: the event API answers only this computer and the tailnet
        if scope.get("type") == "http" and path.startswith(PRIVATE_PATHS):
            if not from_tailnet_or_here(caller_address(scope)):
                response = JSONResponse({"error": "only reachable from this computer or the tailnet"}, 403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class CallerHere:
    """Marks, for the OAuth provider, whether a request comes from this computer, judged by the
    connection's own address (ADR-CV-030). A call through the public address carries its caller."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        here = scope.get("type") == "http" and _loopback(caller_address(scope))
        mark = connect.CALLER_HERE.set(here)
        try:
            await self.app(scope, receive, send)
        finally:
            connect.CALLER_HERE.reset(mark)


#: Sent with every page, so no other site can show it inside its own page and steer clicks or
#: typing into it unseen. The policy is the current way, the second header the older one.
NO_FRAMING = ((b"content-security-policy", b"frame-ancestors 'none'"), (b"x-frame-options", b"DENY"))


def _is_page(headers: list[tuple[bytes, bytes]]) -> bool:
    return (_header(headers, b"content-type") or "").lower().startswith("text/html")


class NoFraming:
    """Marks every HTML page the bridge serves, the sign-in page and /ui/ among them, as one a
    browser must never show inside another site's page."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def marked(message: Message) -> None:
            if message["type"] == "http.response.start" and _is_page(list(message.get("headers", []))):
                kept = [(k, v) for k, v in message["headers"] if k.lower() not in dict(NO_FRAMING)]
                # RULE: a page the bridge serves cannot be shown inside another site
                message = {**message, "headers": [*kept, *NO_FRAMING]}
            await send(message)

        await self.app(scope, receive, marked)


LOCAL_NAMES = ("127.0.0.1", "localhost")
#: The bridge's local port, bound to 127.0.0.1 only and never forwarded (ADR-CV-012).
LOCAL_PORT = 8812
FORWARDING = (b"x-forwarded-for", b"forwarded")


def _loopback(address: str) -> bool:
    ip = _ip(address)
    return ip is not None and ip.is_loopback


def _header(headers: list[tuple[bytes, bytes]], wanted: bytes) -> str | None:
    """The first value of header `wanted`, or None when the request has none."""
    return next((v.decode("latin-1") for n, v in headers if n == wanted), None)


def _forwarded(headers: list[tuple[bytes, bytes]]) -> bool:
    """Whether something, Tailscale included, says it passed the request on."""
    return any(name in FORWARDING or name.startswith(b"tailscale-user-") for name, _ in headers)


def _own(port: Any, scheme: str = "") -> set[str]:
    """The bridge's own local addresses on `port`, each after `scheme`."""
    return {f"{scheme}{name}:{port}" for name in LOCAL_NAMES}


def from_here(scope: Scope, local_port: int) -> bool:
    """Whether a request comes from this computer itself (ADR-CV-012). It must have arrived
    on the bridge's local port, which is bound to 127.0.0.1 and never forwarded: the socket
    says so, never a header. Tailscale and a preview server forward the phone's requests from
    this computer too, so after that nothing may have forwarded it, it must be addressed to
    the bridge's own local address, and a page that sent it must be the bridge's own."""
    # RULE: a request counts as from here only on the local socket
    if tuple(scope.get("server") or ()) != ("127.0.0.1", local_port):
        return False
    peer = str((scope.get("client") or ("", 0))[0])
    port = local_port
    headers = scope.get("headers") or []
    # RULE: a request from another computer is not from here
    if not _loopback(peer):
        return False
    # RULE: a forwarded request is not from here
    if _forwarded(headers):
        return False
    # RULE: a request to another address is not from here
    if _header(headers, b"host") not in _own(port):
        return False
    origin = _header(headers, b"origin")
    # RULE: a request sent by another website is not from here
    return origin is None or origin in _own(port, "http://")


def _scheme(request: Request) -> str:
    """The scheme the caller used: Tailscale says it in X-Forwarded-Proto, last entry counting."""
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[-1].strip().lower()
    return forwarded or request.url.scheme


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def _json_or_none(request: Request) -> Any:
    """The request's JSON body, or None when it is not JSON."""
    try:
        return await request.json()
    except ValueError:
        return None


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class EventHub:
    """Hands each published event to every open stream; a slow stream loses its oldest."""

    def __init__(self, keep: int = 100) -> None:
        self.keep = keep
        # Each open stream's queue, with the event loop that reads it (None outside one).
        self._queues: dict[asyncio.Queue[tuple[str, dict[str, Any] | None]], asyncio.AbstractEventLoop | None] = {}

    @staticmethod
    def _put(q: asyncio.Queue[tuple[str, dict[str, Any] | None]], item: tuple[str, dict[str, Any] | None]) -> None:
        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        q.put_nowait(item)

    def publish(self, event: str, data: dict[str, Any] | None) -> None:
        """Hand an event to every open stream. Safe from any thread: the watcher and the
        tools publish from worker threads, and a queue may only be touched from its own loop."""
        try:
            here: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            here = None
        for q, loop in list(self._queues.items()):
            if loop is None or loop is here:
                self._put(q, (event, data))
                continue
            with contextlib.suppress(RuntimeError):  # a loop already closed has no reader left
                # RULE: an event published from another thread reaches a waiting stream at once
                loop.call_soon_threadsafe(self._put, q, (event, data))

    def listening(self) -> bool:
        """Whether any stream is open, so work done only to tell someone can be skipped."""
        return bool(self._queues)

    @contextlib.contextmanager
    def subscribe(self) -> Any:
        q: asyncio.Queue[tuple[str, dict[str, Any] | None]] = asyncio.Queue(self.keep)
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        self._queues[q] = loop
        try:
            yield q
        finally:
            self._queues.pop(q, None)


HUB = EventHub()
# When this bridge started: a stream that sees it change knows the bridge restarted.
STARTED_AT = datetime.now(UTC).isoformat(timespec="seconds")
log = logging.getLogger("claude_voice")


def _or_else[T](given: T | None, fallback: T) -> T:
    """`given`, or `fallback` when none was given."""
    return given or fallback


def session_of(tool: str, arguments: Any) -> str | None:
    """The session a tool call is aimed at, if it is aimed at one."""
    if tool not in SESSION_TOOLS or not isinstance(arguments, dict):
        return None
    session = arguments.get("session") or arguments.get("session_id") or arguments.get("name")
    return str(session) if session else None


def session_named(body: Any) -> str | None:
    """The session a page's choice names, or None when its body names none."""
    name = body.get("session") if isinstance(body, dict) else None
    # RULE: a choice that names no session is a bad request, not a missing session
    if not isinstance(name, str) or not name:
        return None
    return name


def publish_focus(tool: str, arguments: Any, client: str | None = None) -> None:
    """Called for every tool call: tell open streams which session the caller talked to,
    or only looked at."""
    session = session_of(tool, arguments)
    if session is None:
        return
    # RULE: only talking to a session puts it in focus and a look at it does not
    event = "focus" if tool in TALK_TOOLS else "peek"
    HUB.publish(event, {"session": session, "tool": tool, "client": client, "at": now_iso()})


class EventApi:
    def __init__(
        self,
        store: Any,
        login_secret: str,
        public_url: str,
        check_token: Callable[[str], Awaitable[bool]],
        sessions: Callable[[], dict[str, Any]],
        get_active: Callable[[], dict[str, Any] | None],
        set_active: Callable[[str, str], dict[str, Any]],
        output: Callable[[str, int, int | None], dict[str, Any] | Awaitable[dict[str, Any]]],
        pending: Callable[[str], dict[str, Any]],
        prs: Callable[[str], Awaitable[dict[str, Any]]],
        news: Callable[[str | None], dict[str, Any]],
        roles: Callable[[], dict[str, Any]] | None = None,
        start_role: Callable[[str, str | None], Awaitable[dict[str, Any]]] | None = None,
        clear_active: Callable[[], None] | None = None,
        doctor: Callable[[], dict[str, Any]] | None = None,
        usage: Callable[[], dict[str, Any]] | None = None,
        update_state: Callable[[], dict[str, Any]] | None = None,
        start_update: Callable[[], dict[str, Any]] | None = None,
        bridge: Callable[[], dict[str, Any]] | None = None,
        settings: Any = None,
        software: Callable[[], dict[str, Any]] | None = None,
        work: Callable[[], dict[str, Any]] | None = None,
        detail: Callable[[str], dict[str, Any]] | None = None,
        summary: Callable[[str, str | None], Awaitable[dict[str, Any]]] | None = None,
        update_changes: Callable[[], dict[str, Any]] | None = None,
        ui_origins: list[str] | None = None,
        remote_prompts: Callable[[], list[dict[str, Any]]] | None = None,
        answer_remote: Callable[[str, dict[str, Any]], Awaitable[tuple[int, dict[str, Any]]]] | None = None,
        focus: Callable[[str], tuple[int, dict[str, str]]] | None = None,
        org: Callable[[str | None], dict[str, Any] | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        book: prompts.Book | None = None,
        away: Callable[[bool], bool] | None = None,
        route: Callable[[str, Any, str], dict[str, Any]] | None = None,
        activity: Any = None,
        triage: Callable[[str, str, boxes.Box], str] | None = None,
        calls: Callable[[], Any] | None = None,
        offered: Callable[[], list[str]] | None = None,
        local_port: int = LOCAL_PORT,
        refused: Callable[[str, bool, str], tuple[int, dict[str, Any]]] | None = None,
        offers: Callable[[], list[dict[str, Any]]] | None = None,
        page_secret: PageSecret | None = None,
        switched_off: dict[str, str] | None = None,
        features_off: frozenset[str] = frozenset(),
    ) -> None:
        self.store = store
        self.local_port = local_port  # the only port a request may count as from here on
        self.login_secret = login_secret
        # The page's own secret (#623); without one, only a test bridge signs in with the token.
        self.page_secret = page_secret
        self.public_url = public_url.rstrip("/")
        self.check_token = check_token
        self.sessions, self.get_active, self.set_active = sessions, get_active, set_active
        self.clear_active = clear_active
        self.doctor = doctor
        self.usage = usage
        self.update_state, self.start_update, self.bridge = update_state, start_update, bridge
        self.output, self.pending, self.prs, self.news = output, pending, prs, news
        self.roles = _or_else(roles, lambda: {"roles": []})
        self.start_role = start_role
        self.ui_origins = [o.rstrip("/") for o in ui_origins or []]
        self.settings = settings  # how new sessions start: launch.Settings
        self.software = software
        self.work = work  # what waits on the owner, and the open pull requests: work.Board.report
        self.detail, self.summary = detail, summary
        self.update_changes = update_changes
        # Open questions and approvals; the bridge sweeps out the ones no hook waits on.
        self.book = book or prompts.Book(HUB.publish)
        self.prompts = self.book.items  # by id
        self.away = _or_else(away, lambda app_open: app_open)  # whether a question waits for the phone
        # Questions on other machines, and how to answer one (fleet.Fleet); none without machines.
        self.remote_prompts = _or_else(remote_prompts, lambda: [])
        self.answer_remote = answer_remote
        self.focus = focus  # bring a session's terminal to the front: terminals.Terminals, by id
        # The org chart, read only: every programme with None, or one by its code (None if unknown).
        self.org: Callable[[str | None], dict[str, Any] | None] = _or_else(
            org, lambda code: None if code else {"programmes": []}
        )
        self.clock = clock
        self._failures: list[float] = []
        # Who may answer an approval (routing.sort), recorded on it; every one still goes to the owner.
        self.route = route
        self._sorting: set[asyncio.Task[None]] = set()  # kept, so a running sort is not collected
        self.activity = activity  # where sessions wait or get stuck: activity.Activity, off by default
        self.triage = triage  # why a box came to the owner, logged: boxes.Triager.label; advice only
        self.calls = _or_else(calls, lambda: None)  # the call log (calllog.CallLog), None while it is off
        self.offered = _or_else(offered, lambda: [])  # the names of the tools this bridge offers now
        # The owner's yes or no for a refused call (hook_records.Refusals.decide); None without a queue.
        self.refused = refused
        self.offers = _or_else(offers, lambda: [])  # the refused calls offered for a yes, whole
        # The routes of the groups switched off in the settings, each with its group (ADR-CV-029).
        self.switched_off = switched_off or {}
        self.features_off = features_off  # the groups themselves, for a part that is not a route

    def _router(self, mcp: Any) -> Callable[..., Callable[[Any], Any]]:
        """mcp.custom_route, except that a route of a group that is off gets the refusal instead."""

        def route(path: str, methods: list[str]) -> Callable[[Any], Any]:
            plain = mcp.custom_route(path, methods=methods)
            group = self.switched_off.get(path)
            # RULE: a route of a group that is off answers that it is switched off
            if group is None:
                return plain
            return lambda _handler: plain(self._off(path, group))

        return route

    def _off(self, path: str, group: str) -> Callable[[Request], Awaitable[Response]]:
        async def refuse(request: Request) -> Response:
            signed_in = (
                await self._allowed(request) if request.method == "GET" else not await self._change_allowed(request)
            )
            # RULE: a switched-off route answers only after sign-in
            if not signed_in:
                return JSONResponse({"error": "sign in first"}, 401)
            self._log_off(f"{request.method} {path}")
            error = f"{path} is switched off in the settings ([features] off names {group!r})"
            return JSONResponse({"error": error, "switched_off": group}, 404)

        return refuse

    def _log_off(self, name: str) -> None:
        """One call-log line for a request a switched-off group refused, as for any refusal."""
        calls = self.calls()
        if calls is None:
            return
        with contextlib.suppress(Exception):  # the log never stops an answer
            # RULE: a refused route of an off group leaves one line in the call log
            calls.end(calls.start(name, "page", None), "refused", "switched_off", 0)

    def routes(self, mcp: Any) -> None:
        route = self._router(mcp)
        route("/api/v1/signin", methods=["POST"])(self.signin)
        route("/api/v1/signout", methods=["POST"])(self.signout)
        route("/api/v1/sessions", methods=["GET"])(self.list_sessions)
        route("/api/v1/active", methods=["GET", "PUT", "DELETE"])(self.active)
        route("/api/v1/sessions/{session:path}/output", methods=["GET"])(self.session_output)
        route("/api/v1/sessions/{session:path}/pending", methods=["GET"])(self.session_pending)
        route("/api/v1/sessions/{session:path}/prs", methods=["GET"])(self.session_prs)
        route("/api/v1/sessions/{session:path}/detail", methods=["GET"])(self.session_detail)
        route("/api/v1/sessions/{session:path}/summary", methods=["POST"])(self.session_summary)
        route("/api/v1/sessions/{session:path}/focus", methods=["POST"])(self.session_focus)
        route("/api/v1/whoami", methods=["GET"])(self.whoami)
        route("/api/v1/events", methods=["GET"])(self.events)
        route("/api/v1/roles", methods=["GET"])(self.list_roles)
        route("/api/v1/prompts", methods=["GET", "POST"])(self.prompts_route)
        route("/api/v1/settings", methods=["GET", "PUT"])(self.settings_route)
        route("/api/v1/prompts/{prompt}/wait", methods=["GET"])(self.wait_prompt)
        route("/api/v1/prompts/{prompt}/close", methods=["POST"])(self.close_prompt)
        # Last, and taking a slash: a question on another machine is "laptop-a/3".
        route("/api/v1/prompts/{prompt:path}", methods=["POST"])(self.answer_prompt)
        route("/api/v1/doctor", methods=["GET"])(self.dependencies)
        route("/api/v1/usage", methods=["GET"])(self.usage_now)
        route("/api/v1/update", methods=["GET", "POST"])(self.update)
        route("/api/v1/health/software", methods=["GET"])(self.software_health)
        route("/api/v1/work", methods=["GET"])(self.work_now)
        route("/api/v1/update/changes", methods=["GET"])(self.changes)
        route("/api/v1/bridge", methods=["GET"])(self.bridge_now)
        route("/api/v1/roles/{role}/start", methods=["POST"])(self.role_start)
        route("/api/v1/org", methods=["GET"])(self.org_chart)
        route("/api/v1/org/{programme}", methods=["GET"])(self.org_chart)
        route("/api/v1/activity", methods=["GET", "POST"])(self.activity_switch)
        route("/api/v1/activity/clear", methods=["POST"])(self.activity_clear)
        route("/api/v1/activity/series", methods=["GET"])(self.activity_series)
        route("/api/v1/activity/now", methods=["GET"])(self.activity_now)
        route("/api/v1/calls/totals", methods=["GET"])(self.call_totals)
        route("/api/v1/calls/recent", methods=["GET"])(self.recent_calls)
        route("/api/v1/calls/day/{day}/{tool}", methods=["GET"])(self.day_calls)
        route("/api/v1/refused", methods=["GET"])(self.refused_list)
        route("/api/v1/refused/{row}", methods=["POST"])(self.refused_answer)

    # -- who is asking ---------------------------------------------------------------

    async def _bearer(self, request: Request) -> bool:
        auth = request.headers.get("authorization", "")
        return auth.startswith("Bearer ") and await self.check_token(auth[len("Bearer ") :])

    def _mark(self) -> str | None:
        """Which page secret a sign-in is made and checked under; a test bridge has a fixed one."""
        return self.page_secret.mark() if self.page_secret is not None else TOKEN_MARK

    def _cookie(self, request: Request) -> bool:
        token = request.cookies.get(COOKIE)
        return token is not None and self.store.web_session_valid(_hash(token), self._mark())

    def _page_problem(self) -> str | None:
        """Why no page sign-in can pass now; a test bridge without a page secret has none."""
        return self.page_secret.problem() if self.page_secret is not None else None

    def _secret_ok(self, secret: str) -> bool:
        if self.page_secret is not None:
            return self.page_secret.matches(secret)
        return hmac.compare_digest(secret.encode(), self.login_secret.encode())

    def _link_ok(self, code: str) -> bool:
        """Whether a sign-in link holds under the current secret and has not been used; a link
        that holds is used up here."""
        now = self.store.clock()  # the wall clock the link's end time was written in
        if self.page_secret is not None:
            found = self.page_secret.link(code, now=now)
        else:
            found = link_number(self.login_secret, code, now=now)
        # A forged or late link names a number too; it must not take it up from the real one.
        # RULE: a link is marked used only after its hash and end time hold
        return found is not None and self.store.use_link(*found)

    async def _allowed(self, request: Request) -> bool:
        return await self._bearer(request) or self._cookie(request)

    def _same_site(self, request: Request) -> bool:
        origin = (request.headers.get("origin") or "").rstrip("/")
        # The scheme the page was reached by: Tailscale's https forward arrives over plain http.
        own = (self.public_url, f"{_scheme(request)}://{request.url.netloc}")
        return bool(origin) and (origin in own or origin in self.ui_origins)

    async def _change_allowed(self, request: Request) -> Response | None:
        """None when the caller may change something; otherwise the refusal."""
        if await self._bearer(request):
            return None  # a bearer token is not sent by a browser on its own
        if not self._cookie(request):
            return JSONResponse({"error": "sign in first"}, 401)
        # RULE: a change sent from another site is refused
        if not self._same_site(request):  # a page elsewhere cannot change the choice
            return JSONResponse({"error": "not from an allowed page"}, 403)
        return None

    # -- signing in ------------------------------------------------------------------

    async def signin(self, request: Request) -> Response:
        now = self.clock()
        self._failures = [t for t in self._failures if now - t < FAILURE_WINDOW]
        # RULE: guessing the secret on the page stops after five wrong tries
        if len(self._failures) >= MAX_FAILURES:
            return JSONResponse({"error": "too many wrong tries; wait ten minutes"}, 429)
        problem = self._page_problem()
        if problem:
            return JSONResponse({"error": problem}, 503)
        mark = self._mark()
        refused = await self._credentials_refused(request)
        if refused:
            # RULE: a wrong sign in link counts against the same five tries
            self._failures.append(now)
            return JSONResponse({"error": refused}, 401)
        token = secrets.token_urlsafe(32)
        if not self.store.add_web_session(_hash(token), SIGN_IN_SECONDS, mark=mark):
            return JSONResponse({"error": "the page secret changed meanwhile; sign in again"}, 409)
        response = Response(status_code=204)
        response.set_cookie(
            COOKIE,
            token,
            max_age=SIGN_IN_SECONDS,
            httponly=True,
            samesite="strict",
            secure=_scheme(request) == "https",  # a browser drops a secure cookie on a plain http page
            path="/api",
        )
        return response

    async def _credentials_refused(self, request: Request) -> str | None:
        """Why the secret or sign-in link the page sent lets nobody in, or None when it holds."""
        try:
            body = await request.json()
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        if "link" in body:  # a sign-in link from the code `page-secret new` draws (ADR-CV-028)
            return None if self._link_ok(str(body["link"])) else LINK_REFUSED
        return None if self._secret_ok(str(body.get("secret", ""))) else "wrong secret"

    async def signout(self, request: Request) -> Response:
        refused = await self._change_allowed(request)
        if refused:
            return refused
        token = request.cookies.get(COOKIE)
        if token:
            self.store.drop_web_session(_hash(token))
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, path="/api")
        return response

    # -- reading and choosing --------------------------------------------------------

    async def list_sessions(self, request: Request) -> Response:
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        return JSONResponse({**self.sessions(), "active": self.get_active()}, headers={"Cache-Control": "no-store"})

    async def active(self, request: Request) -> Response:
        if request.method == "GET":
            if not await self._allowed(request):
                return JSONResponse({"error": "sign in first"}, 401)
            return JSONResponse(self.get_active())
        refused = await self._change_allowed(request)
        if refused:
            return refused
        if request.method == "DELETE":
            if self.clear_active is not None:
                self.clear_active()
            return Response(status_code=204)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        name = session_named(body)
        if name is None:
            return JSONResponse({"error": NO_SESSION_NAMED}, 400)
        try:
            return JSONResponse(self.set_active(name, "page"))
        except LookupError as exc:
            return JSONResponse({"error": str(exc)}, 404)

    async def _one(self, request: Request, read: Callable[[str], Any]) -> Response:
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        try:
            out = read(request.path_params["session"])
            if asyncio.iscoroutine(out):
                out = await out
        except LookupError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    async def session_output(self, request: Request) -> Response:
        limit = int(request.query_params.get("limit", "6") or 6)
        after = request.query_params.get("after")
        return await self._one(request, lambda s: self.output(s, limit, int(after) if after else None))

    async def session_pending(self, request: Request) -> Response:
        return await self._one(request, self.pending)

    async def session_prs(self, request: Request) -> Response:
        return await self._one(request, self.prs)

    async def session_detail(self, request: Request) -> Response:
        if self.detail is None:
            return JSONResponse({"error": "not available"}, 404)
        return await self._one(request, self.detail)

    async def whoami(self, request: Request) -> Response:
        """Whether the page asking is on this computer itself, so it may offer to open a
        session's terminal. It says nothing about the bridge, so it needs no signing in."""
        return JSONResponse({"here": from_here(request.scope, self.local_port)}, headers={"Cache-Control": "no-store"})

    async def session_focus(self, request: Request) -> Response:
        """Bring a session's terminal to the front on this computer (ADR-CV-012)."""
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        # RULE: only a request from here may bring a terminal to the front
        if not from_here(request.scope, self.local_port):
            return JSONResponse({"reason": "not_here"}, 403)
        if self.focus is None:
            return JSONResponse({"reason": "no_window_list"}, 501)
        # The desktop is asked through programs that may take a moment; the bridge keeps answering.
        status, body = await asyncio.to_thread(self.focus, request.path_params["session"])
        return JSONResponse(body, status, headers={"Cache-Control": "no-store"})

    async def session_summary(self, request: Request) -> Response:
        """Ask for a fresh summary: 202 at once; the stream says when it is ready."""
        if self.summary is None:
            return JSONResponse({"error": "not available"}, 404)
        refused = await self._change_allowed(request)
        if refused:
            return refused
        try:
            body = await request.json()
        except ValueError:
            body = {}
        language = body.get("language") if isinstance(body, dict) else None
        try:
            out = await self.summary(request.path_params["session"], str(language) if language else None)
        except LookupError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        return JSONResponse(out, 202)

    async def dependencies(self, request: Request) -> Response:
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        if self.doctor is None:
            return JSONResponse({"error": "no doctor here"}, 404)
        report = await asyncio.to_thread(self.doctor)
        return JSONResponse(report, headers={"Cache-Control": "no-store"})

    async def _call_log(self, request: Request, read: Callable[[Any], dict[str, Any]]) -> Response:
        """One read of the call log (docs/call-log.md), signed in; a bad day, tool or limit is a 400."""
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        log = self.calls()
        if log is None:
            return JSONResponse({"error": "the call log is off here"}, 404)
        try:
            out = await asyncio.to_thread(read, log)  # the lines are read from a file
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    async def call_totals(self, request: Request) -> Response:
        """Calls per Oslo day and tool, with median and p95, and the tools no one called."""
        query = request.query_params
        today = date.fromisoformat(calllog.oslo_day(time.time()))
        first = query.get("from") or (today - timedelta(days=calllog.SHOWN_DAYS - 1)).isoformat()
        last = query.get("to") or today.isoformat()
        return await self._call_log(request, lambda log: log.totals_between(first, last, self.offered()))

    async def recent_calls(self, request: Request) -> Response:
        """The last calls, newest first, and the calls running now."""
        raw = request.query_params.get("limit", "20")
        # RULE: the recent calls limit is a whole number from 1 to 100
        if not raw.isdigit() or not 1 <= int(raw) <= 100:
            return JSONResponse({"error": "limit is a whole number from 1 to 100"}, 400)
        return await self._call_log(request, lambda log: log.recent(int(raw)))

    async def day_calls(self, request: Request) -> Response:
        """One day's calls to one tool, for a tapped cell on the map."""
        day, tool = request.path_params["day"], request.path_params["tool"]
        return await self._call_log(request, lambda log: log.day_calls(day, tool, self.offered()))

    async def usage_now(self, request: Request) -> Response:
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        if self.usage is None:
            return JSONResponse({"error": "no usage here"}, 404)
        return JSONResponse(self.usage(), headers={"Cache-Control": "no-store"})

    async def changes(self, request: Request) -> Response:
        """The commits an update would bring, grouped by kind."""
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        if self.update_changes is None:
            return JSONResponse({"error": "no updates here"}, 404)
        try:
            out = await asyncio.to_thread(self.update_changes)  # a fetch from GitHub takes a moment
        except LookupError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    async def software_health(self, request: Request) -> Response:
        """How the repositories are doing: their quality measures, trends and checks.
        The report kept from the last build, at once; the bridge builds it behind (`measured_at`)."""
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        if self.software is None:
            return JSONResponse({"error": "not available"}, 404)
        out = self.software()
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    async def work_now(self, request: Request) -> Response:
        """What waits on the owner, read fresh, and every open pull request, kept a minute."""
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        if self.work is None:
            return JSONResponse({"error": "not available"}, 404)
        out = await asyncio.to_thread(self.work)  # GitHub takes a moment
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    async def update(self, request: Request) -> Response:
        if self.update_state is None or self.start_update is None:
            return JSONResponse({"error": "no updates here"}, 404)
        if request.method == "GET":
            if not await self._allowed(request):
                return JSONResponse({"error": "sign in first"}, 401)
            return JSONResponse(self.update_state(), headers={"Cache-Control": "no-store"})
        refused = await self._change_allowed(request)
        if refused:
            return refused
        try:
            return JSONResponse(self.start_update(), status_code=202)
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, 409)
        except LookupError as exc:
            return JSONResponse({"error": str(exc)}, 404)

    async def bridge_now(self, request: Request) -> Response:
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        if self.bridge is None:
            return JSONResponse({"error": "not here"}, 404)
        return JSONResponse(self.bridge(), headers={"Cache-Control": "no-store"})

    # -- how new sessions start --------------------------------------------------------

    async def settings_route(self, request: Request) -> Response:
        if self.settings is None:
            return JSONResponse({"error": "not available"}, 404)
        if request.method == "GET":
            if not await self._allowed(request):
                return JSONResponse({"error": "sign in first"}, 401)
            return JSONResponse(self.settings.get(), headers={"Cache-Control": "no-store"})
        refused = await self._change_allowed(request)
        if refused:
            return refused
        try:
            body = await request.json()
        except ValueError:
            body = None
        # RULE: a setting that does not exist or does not fit is refused
        try:
            now = self.settings.change(body)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        log.info("settings -> %s", json.dumps({k: now[k] for k in ("remote_control", "start_in")}))
        HUB.publish("settings", now)
        return JSONResponse(now)

    # -- questions and approvals from the phone -------------------------------------

    @staticmethod
    def _readable(tool: str, tool_input: Any) -> tuple[str, bool]:
        """What an approval would run, short enough to read before saying yes."""
        if not isinstance(tool_input, dict):
            text = str(tool_input)
        elif tool == "Bash":
            text = str(tool_input.get("command", ""))
        elif "file_path" in tool_input:
            text = str(tool_input["file_path"])
        else:
            text = json.dumps(tool_input, ensure_ascii=False)
        return (text[:300], True) if len(text) > 300 else (text, False)

    def _approval(self, prompt: dict[str, Any], body: dict[str, Any]) -> None:
        """Fill in what an approval would run, and how it was sorted."""
        prompt["tool"] = str(body.get("tool", ""))
        prompt["input"], prompt["cut"] = self._readable(prompt["tool"], body.get("input"))
        # The whole input, and the folder it would run in, kept for sorting. Never published.
        prompt["raw_input"], prompt["cwd"] = body.get("input"), str(body.get("cwd") or "")
        # Sorting and labelling read folders, so they run in a thread and land on the prompt later.
        if self.route is not None:
            self._aside(self._sort(prompt, body))
        if self.triage is not None:
            self._aside(self._label(prompt, body))

    def _aside(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.get_running_loop().create_task(work)
        self._sorting.add(task)
        task.add_done_callback(self._sorting.discard)

    async def _label(self, prompt: dict[str, Any], body: dict[str, Any]) -> None:
        assert self.triage is not None
        box = boxes.Box(prompt["tool"], body.get("input"), str(body.get("cwd") or ""), str(body.get("mode") or ""))
        try:
            why = await asyncio.to_thread(self.triage, prompt["id"], prompt["session"], box)
        except Exception:
            log.exception("could not label the prompt %s", prompt.get("id"))
            return
        # RULE: each box that reaches the owner says why it came
        prompt["cause"] = why

    async def _sort(self, prompt: dict[str, Any], body: dict[str, Any]) -> None:
        assert self.route is not None
        try:
            routed = await asyncio.to_thread(self.route, prompt["tool"], body.get("input"), str(body.get("cwd") or ""))
        except Exception:
            log.exception("could not sort the prompt %s", prompt.get("id"))
            return
        # RULE: an opened approval records how it was sorted and still goes to the owner
        prompt["routed"] = routed

    def _public(self, prompt: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in prompt.items() if k not in ("done", "loop", "answer", "raw_input", "cwd", "hook")}

    async def prompts_route(self, request: Request) -> Response:
        if request.method == "GET":
            if not await self._allowed(request):
                return JSONResponse({"error": "sign in first"}, 401)
            # RULE: the phone page never lists a box on the screen
            open_ = [self._public(p) for p in self.prompts.values() if self.book.answerable(p)]
            open_ += self.remote_prompts()
            return JSONResponse({"prompts": open_}, headers={"Cache-Control": "no-store"})
        if not await self._bearer(request):  # only the hook on this computer opens prompts
            return JSONResponse({"error": "sign in first"}, 401)
        body = await request.json()
        kind = body.get("kind")
        not_held = self._not_held(kind)
        if not_held is not None:
            return not_held
        prompt: dict[str, Any] = {
            "id": secrets.token_hex(8),
            "session": str(body.get("session_id", "")),
            "kind": kind,
            "asked_at": now_iso(),
            "answer": None,
            "done": asyncio.Event(),
            "loop": asyncio.get_running_loop(),  # where the hook's wait runs, to wake it from any thread
        }
        if kind == "question":
            prompt["question"] = self._question(body)
            # Boxes have their own log; a question gets one line here, never its text or options.
            # RULE: an opened question is logged with its id session and kind never its text
            log.info("prompt %s opened for %s: question", prompt["id"], boxes.shown(prompt["session"]))
        else:
            self._approval(prompt, body)
        self.book.add(prompt)
        HUB.publish("prompt", self._public(prompt))
        # RULE: a question waits for the phone only while the owner is away from the laptop
        wait = await self._away()
        return JSONResponse({"id": prompt["id"], "wait": wait})

    def _not_held(self, kind: Any) -> Response | None:
        """Why the bridge holds no prompt of this kind, or None when it does."""
        if kind not in ("question", "approval"):
            return JSONResponse({"error": "kind is question or approval"}, 400)
        # With questions switched off none is held: the hook steps aside and the terminal asks.
        # RULE: with questions off a question stays at the terminal
        if kind == "question" and "questions" in self.features_off:
            return JSONResponse({"wait": False, "switched_off": "questions"})
        return None

    @staticmethod
    def _question(body: dict[str, Any]) -> dict[str, Any]:
        """The first question the hook sent, with its options, in the form the phone shows."""
        first = ((body.get("question") or {}).get("questions") or [{}])[0]
        return {
            "text": str(first.get("question", "")),
            "header": str(first.get("header", "")),
            "options": [
                {"label": str(o.get("label", "")), "description": str(o.get("description", ""))}
                for o in first.get("options") or []
                if isinstance(o, dict)
            ],
            "multi": bool(first.get("multiSelect")),
        }

    async def _away(self) -> bool:
        """Whether the owner is away; the desktop may take seconds to say, so it is asked aside."""
        # RULE: reading the desktop never holds up the bridge
        return await asyncio.to_thread(self.away, HUB.listening())

    _fits = staticmethod(answers.fits)  # the same check a spoken answer gets

    async def answer_prompt(self, request: Request) -> Response:
        refused = await self._change_allowed(request)
        if refused:
            return refused
        prompt = self.prompts.get(request.path_params["prompt"])
        if prompt is None and self.answer_remote is not None and "/" in request.path_params["prompt"]:
            status, answer = await self.answer_remote(request.path_params["prompt"], await request.json())
            return JSONResponse(answer, status)
        if prompt is None or prompt["answer"] is not None:
            return JSONResponse({"error": "this prompt is gone"}, 404)
        body = await request.json()
        # RULE: an answer that does not fit the prompt is refused
        reason = self._fits(prompt, body)
        if reason:
            return JSONResponse({"error": reason}, 409)
        return self._settle(prompt, body, "page" if self._cookie(request) else "bearer")

    def _settle(self, prompt: dict[str, Any], body: dict[str, Any], by: str) -> Response:
        """Record the answer, or refuse it when the prompt no longer waits."""
        # RULE: answering a box on the screen gives 410 and never answered true
        if not answers.settle(self.book, prompt, body, by, HUB.publish):
            return JSONResponse({"answered": False, "say": answers.ON_SCREEN_SAY}, 410)
        return JSONResponse({"id": prompt["id"], "answered": True})

    async def refused_list(self, request: Request) -> Response:
        """The refused calls the owner may say yes to, each shown whole (#413). A call is shown
        as it would run, unmasked, so only the signed-in page reads it, never the voice."""
        # RULE: only the signed-in page reads a refused call whole
        if await self._bearer(request) or not self._cookie(request):
            return JSONResponse({"error": "sign in on the page"}, 401)
        return JSONResponse({"rows": self.offers()}, headers={"Cache-Control": "no-store"})

    async def refused_answer(self, request: Request) -> Response:
        """The owner's yes or no, from the page, for one refused call in the queue (#413)."""
        refused = await self._page_only(request)
        if refused:
            return refused
        body = await _json_or_none(request)
        yes = body.get("yes") if isinstance(body, dict) else None
        if not isinstance(yes, bool):
            return JSONResponse({"error": 'send {"yes": true} or {"yes": false}'}, 400)
        if self.refused is None:
            return JSONResponse({"error": "gone"}, 404)
        signin = _hash(request.cookies.get(COOKIE) or "")[:12]  # which sign-in, never the cookie
        status, said = self.refused(request.path_params["row"], yes, signin)
        return JSONResponse(said, status)

    async def _page_only(self, request: Request) -> Response | None:
        """None when the request comes from the signed-in page itself, at the bridge's own address,
        as JSON; otherwise the refusal. A bearer token, which the voice and every other client
        carry, is never enough, so no voice tool can say yes to a refused call."""
        # RULE: only the signed-in page at the bridge's own address answers a refused call
        if await self._bearer(request) or not self._cookie(request):
            return JSONResponse({"error": "sign in on the page"}, 401)
        origin = (request.headers.get("origin") or "").rstrip("/")
        if origin not in (self.public_url, f"{_scheme(request)}://{request.url.netloc}"):
            return JSONResponse({"error": "not from the bridge's own page"}, 403)
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return JSONResponse({"error": "send JSON"}, 415)
        return None

    async def wait_prompt(self, request: Request) -> Response:
        if not await self._bearer(request):
            return JSONResponse({"error": "sign in first"}, 401)
        prompt = self.prompts.get(request.path_params["prompt"])
        if prompt is None:
            return JSONResponse({"error": "this prompt is gone"}, 404)
        # RULE: a wait on a box on the screen is refused and does not list it as waiting
        if prompt.get("state") == "on_screen":
            return JSONResponse({"answered": False, "say": answers.ON_SCREEN_SAY}, 410)
        seconds = min(float(request.query_params.get("seconds", "30") or 30), 60.0)
        with self.book.waiting(prompt):
            back = await self._wait_while_away(prompt, seconds)
        if back:
            return JSONResponse({"error": "the owner is back at the laptop"}, 409)
        if prompt["answer"] is None:
            return Response(status_code=204)
        self.prompts.pop(prompt["id"], None)
        return JSONResponse(prompt["answer"])

    async def _wait_while_away(self, prompt: dict[str, Any], seconds: float) -> bool:
        """Wait for the phone's answer; True once the owner is back at the laptop first."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            step = min(left, RECHECK)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(prompt["done"].wait(), step)
            if prompt["answer"] is not None:
                return False
            # RULE: a waiting prompt goes back to the screen once the owner is back
            if step == RECHECK and not await self._away():
                return True
        return False

    async def close_prompt(self, request: Request) -> Response:
        if not await self._bearer(request):
            return JSONResponse({"error": "sign in first"}, 401)
        how = str((await request.json()).get("how", "screen"))
        prompt = self.book.close(request.path_params["prompt"], how)
        if prompt is not None:
            log.info("prompt %s for %s left to the %s", prompt["id"], prompt["session"], how)
        return Response(status_code=204)

    # -- roles -----------------------------------------------------------------------

    async def list_roles(self, request: Request) -> Response:
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        return JSONResponse(self.roles(), headers={"Cache-Control": "no-store"})

    async def role_start(self, request: Request) -> Response:
        refused = await self._change_allowed(request)
        if refused:
            return refused
        if self.start_role is None:
            return JSONResponse({"error": "no roles here"}, 404)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        task = (body or {}).get("task")
        try:
            return JSONResponse(await self.start_role(request.path_params["role"], str(task) if task else None))
        except LookupError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        except Exception as exc:  # the start failed; say why
            return JSONResponse({"error": str(getattr(exc, "message", exc))}, 502)

    # -- the org chart ---------------------------------------------------------------

    async def org_chart(self, request: Request) -> Response:
        """Every programme, or one programme's roles and who fills them. Only read: the
        chart changes in its file, never through the API."""
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        wanted = request.path_params.get("programme")
        found = self.org(wanted)
        if found is None:
            return JSONResponse({"error": f"no programme {wanted!r}"}, 404)
        return JSONResponse(found, headers={"Cache-Control": "no-store"})

    # -- the activity view (docs/activity.md) ---------------------------------------------

    async def _activity_refused(self, request: Request, change: bool = False) -> Response | None:
        if change:
            refused = await self._change_allowed(request)
            if refused:
                return refused
        elif not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        if self.activity is None:
            return JSONResponse({"error": "not available"}, 404)
        return None

    async def activity_switch(self, request: Request) -> Response:
        """Whether the activity view is on, and until when; POST switches it."""
        refused = await self._activity_refused(request, change=request.method == "POST")
        if refused:
            return refused
        if request.method == "POST":
            try:
                body = await request.json()
            except ValueError:
                body = None
            try:
                await asyncio.to_thread(self.activity.switch, body)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)
        out = await asyncio.to_thread(self.activity.state, from_here(request.scope, self.local_port))
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    async def activity_clear(self, request: Request) -> Response:
        refused = await self._activity_refused(request, change=True)
        if refused:
            return refused
        await asyncio.to_thread(self.activity.clear)
        return JSONResponse({"cleared": True})

    async def activity_series(self, request: Request) -> Response:
        """Counts per bucket over a window, for one session, one programme or all."""
        refused = await self._activity_refused(request)
        if refused:
            return refused
        scope, window = request.query_params.get("scope", "all"), request.query_params.get("window", "1h")
        try:
            here = from_here(request.scope, self.local_port)
            out = await asyncio.to_thread(self.activity.series, scope, window, here)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        if out is None:  # unknown and not allowed look the same
            return JSONResponse({"error": "no such scope"}, 404)
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    async def activity_now(self, request: Request) -> Response:
        """What each session is doing now; 404 while the view is off."""
        refused = await self._activity_refused(request)
        if refused:
            return refused
        scope = request.query_params.get("scope", "all")
        out = await asyncio.to_thread(self.activity.now, scope, from_here(request.scope, self.local_port))
        if out is None:
            return JSONResponse({"error": "the activity view is off, or no such scope"}, 404)
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    # -- the live stream -------------------------------------------------------------

    async def events(self, request: Request) -> Response:
        if not await self._allowed(request):
            return JSONResponse({"error": "sign in first"}, 401)
        limit = int(request.query_params.get("max_events", "0") or 0)  # 0: until the caller leaves
        return StreamingResponse(
            self._stream(limit), media_type="text/event-stream", headers={"Cache-Control": "no-store"}
        )

    async def _stream(self, limit: int) -> AsyncIterator[str]:
        sent = 0
        cursor = self.news(None)["cursor"]
        quiet = 0.0
        with HUB.subscribe() as queue:
            yield ": connected\n\n"
            yield f"event: hello\ndata: {json.dumps({'started_at': STARTED_AT})}\n\n"
            while not limit or sent < limit:
                try:
                    event, data = await asyncio.wait_for(queue.get(), NEWS_SECONDS)
                    yield f"event: {event}\ndata: {json.dumps(data)}\n\n"
                    sent += 1
                    continue
                except TimeoutError:
                    pass
                news = self.news(cursor)
                cursor = news["cursor"]
                for item in news["events"]:
                    yield f"event: news\ndata: {json.dumps(item, default=str)}\n\n"
                    sent += 1
                quiet += NEWS_SECONDS
                if quiet >= KEEP_ALIVE_SECONDS:
                    quiet = 0.0
                    yield ": keep-alive\n\n"
