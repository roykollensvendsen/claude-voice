"""Which apps may sign in to the bridge from outside (ADR-CV-030).

The settings file's `[connect]` names them; with none, the one entry is the Claude app,
with the return address Anthropic documents for its connectors. An app is judged by its
return address, character for character. This first build only reports: a sign-up or a
sign-in that would be refused is logged and let through.
"""

from __future__ import annotations

import ipaddress
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

#: The return address of the hosted Claude apps (web, Desktop, mobile and Cowork), from
#: https://claude.com/docs/connectors/building/authentication.
CLAUDE_REDIRECT = "https://claude.ai/api/mcp/auth_callback"
FROM_MODES = ("report", "enforce")
APP_KEYS = {"name", "redirect", "from", "from_mode"}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}  # as urlsplit gives the host: lower case, no brackets

#: Whether the request being served comes from this computer, judged by the connection's own
#: address. A middleware sets it for each request, since registration is not handed one.
CALLER_HERE: ContextVar[bool] = ContextVar("connect_caller_here", default=False)


class ConnectError(ValueError):
    """A `[connect]` table the bridge will not start with, and why."""


@dataclass(frozen=True)
class App:
    name: str
    redirect: str | None = None  # the exact return address; None for loopback
    loopback: bool = False  # loopback's host on any port, from this computer only
    ranges: tuple[str, ...] = ()  # `from`, checked in a later build
    from_mode: str = "report"


BUILT_IN = {"claude": App("claude", CLAUDE_REDIRECT), "loopback": App("loopback", loopback=True)}


@dataclass(frozen=True)
class Connect:
    apps: tuple[App, ...] = (BUILT_IN["claude"],)

    def names(self) -> list[str]:
        return [app.name for app in self.apps]

    def refusal(self, redirects: list[str], here: bool) -> str | None:
        """Why a sign-up or a sign-in returning to `redirects` would be refused, or None."""
        for uri in redirects:
            # RULE: a return address no allowed app names would be refused
            if not any(_allows(app, uri, here) for app in self.apps):
                return f"{_host(uri)} is not the return address of an allowed app ({', '.join(self.names()) or 'none'})"
        return None


def _host(uri: str) -> str:
    return urlsplit(uri).netloc or "no host"


def _loopback_uri(uri: str) -> bool:
    """Whether `uri` returns to this computer, judged by the host the address really names. An
    address that carries a user part is never loopback."""
    parts = urlsplit(uri)
    return parts.scheme in ("http", "https") and "@" not in parts.netloc and parts.hostname in LOOPBACK_HOSTS


def _allows(app: App, uri: str, here: bool) -> bool:
    if app.loopback:
        # RULE: loopback is allowed only for a registration from this computer
        return here and _loopback_uri(uri)
    return uri == app.redirect


def parse(raw: Any) -> Connect:
    """`[connect]`, or the default list. Anything the record does not allow stops the bridge."""
    if raw is None:
        return Connect()
    if not isinstance(raw, dict):
        raise ConnectError("[connect] is not a table; write [connect] and apps = [...] under it")
    for key in raw.keys() - {"apps", "app"}:
        raise ConnectError(f"[connect] {key} is not a setting; the keys are apps and [[connect.app]]")
    defined = _defined(raw.get("app", []))
    names = raw.get("apps", ["claude"])
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ConnectError(f"[connect] apps = {names!r} is not a list of app names")
    known = {**BUILT_IN, **defined}
    for name in names:
        # RULE: an unknown or empty name in connect apps stops the bridge
        if name not in known:
            raise ConnectError(f"[connect] apps names {name!r}, which is not an app; the apps are {', '.join(known)}")
    return Connect(tuple(known[name] for name in dict.fromkeys(names)))


def _defined(tables: Any) -> dict[str, App]:
    if not isinstance(tables, list):
        raise ConnectError("[connect] app is not a list of tables; write each as [[connect.app]]")
    apps: dict[str, App] = {}
    for table in tables:
        app = _app(table)
        if app.name in apps:
            raise ConnectError(f"[[connect.app]] {app.name!r} is defined twice")
        apps[app.name] = app
    return apps


def _app(table: Any) -> App:
    if not isinstance(table, dict):
        raise ConnectError("[[connect.app]] is not a table")
    name = table.get("name")
    if not isinstance(name, str) or not name:
        raise ConnectError("[[connect.app]] has no name")
    # RULE: a defined app may not take a built-in name
    if name in BUILT_IN:
        raise ConnectError(f"[[connect.app]] {name!r} takes a built-in name; give the app a name of its own")
    for key in table.keys() - APP_KEYS:
        keys = ", ".join(sorted(APP_KEYS))
        raise ConnectError(f"[[connect.app]] {name!r}: {key} is not a setting; the keys are {keys}")
    ranges = _ranges(name, table.get("from", []))
    return App(name, _redirect(name, table.get("redirect")), False, ranges, _mode(name, table))


def _redirect(name: str, value: Any) -> str:
    parts = urlsplit(value) if isinstance(value, str) else None
    # RULE: a connect redirect that is not a whole https address stops the bridge
    if parts is None or parts.scheme != "https" or not parts.hostname or parts.fragment:
        raise ConnectError(f"[[connect.app]] {name!r}: redirect = {value!r} is not a whole https address")
    return str(value)


def _ranges(name: str, value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(r, str) for r in value):
        raise ConnectError(f"[[connect.app]] {name!r}: from = {value!r} is not a list of address ranges")
    for text in value:
        try:
            ipaddress.ip_network(text)
        except ValueError:
            raise ConnectError(f"[[connect.app]] {name!r}: from has {text!r}, which is not an address range") from None
    return tuple(value)


def _mode(name: str, table: dict[str, Any]) -> str:
    mode = table.get("from_mode", "report")
    if mode not in FROM_MODES:
        raise ConnectError(f"[[connect.app]] {name!r}: from_mode = {mode!r} is not report or enforce")
    return str(mode)
