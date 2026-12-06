"""The doctor's checks on OpenCode (harness layer v1.2, k2 and f3).

Every session runs as the owner, so the one thing that keeps a session from driving the
owner's OpenCode server is the server's own password. The first check calls the server once
without it and expects 401. Only the status is taken, never the body, since the body could
hold session text.

OpenCode also has its own ways in from other devices: machines, and one-time pair links.
The second check names machines it lists. Pair links have no read-only list, so the check
only says they are not seen. The service's own config is never read, since it may hold the
password.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Protocol
from urllib.parse import urlsplit

from .doctor import LOOPBACK_NAMES, check

#: A call that needs the password and changes nothing.
PROBE_PATH = "/api/session"
PROBE_SECONDS = 3.0


class Host(Protocol):
    def which(self, name: str) -> str | None: ...
    def run(self, *command: str) -> tuple[int, str]: ...


def http_status(url: str) -> int | None:
    """The HTTP status a GET of `url` gets with no credentials, or None when nothing answers.
    The body is never read."""
    request = urllib.request.Request(url, method="GET")  # noqa: S310 - a loopback address, checked by the caller
    try:
        with urllib.request.urlopen(request, timeout=PROBE_SECONDS) as answer:  # noqa: S310
            return int(answer.status)
    except urllib.error.HTTPError as refused:
        refused.close()
        return int(refused.code)
    except (OSError, ValueError):
        return None


def _here(address: str) -> bool:
    try:
        parts = urlsplit(address)
        return parts.scheme in ("http", "https") and parts.hostname in LOOPBACK_NAMES
    except ValueError:
        return False


AFFECTS = "who can drive your OpenCode sessions: without a password, any program on this computer can"
FIX = "Set OPENCODE_PASSWORD through secret-box, then `opencode service restart`"


def login(host: Host, status: Callable[[str], int | None] = http_status) -> dict[str, Any]:
    """Whether the owner's OpenCode server refuses a call made without its password."""
    if not host.which("opencode"):
        return check("opencode_login", "OpenCode asks for its password", True, "OpenCode is not installed")
    code, out = host.run("opencode", "service", "status")
    address = out.strip().splitlines()[0].strip() if code == 0 and out.strip() else ""
    if not address:
        return check("opencode_login", "OpenCode asks for its password", True, "OpenCode's server is not running")
    # RULE: the server is called only on this computer
    if not _here(address):
        detail = f"OpenCode's server is at {address}, not on this computer, so it was not called"
        return check("opencode_login", "OpenCode asks for its password", False, detail, affects=AFFECTS, fix=FIX)
    answered = status(address.rstrip("/") + PROBE_PATH)
    if answered is None:
        return check("opencode_login", "OpenCode asks for its password", True, "OpenCode's server is not running")
    # RULE: a server that lets a call without the password through is named with the fix
    ok = answered == 401
    detail = "a call without the password is refused (401)" if ok else f"a call without the password got {answered}"
    return check("opencode_login", "OpenCode asks for its password", ok, detail, affects=AFFECTS, fix=FIX)


def checks(host: Host, status: Callable[[str], int | None] = http_status) -> list[dict[str, Any]]:
    """Both OpenCode checks, for the doctor's report."""
    return [login(host, status), machines(host)]


def machines(host: Host) -> dict[str, Any]:
    """Whether OpenCode lists machines of its own, a second way into the owner's sessions."""
    affects = (
        "other devices reaching your OpenCode sessions past the hub's pairing; "
        "pair links from `opencode pair` are not seen, so check those yourself"
    )
    title = "OpenCode has no machines of its own"
    if not host.which("opencode"):
        return check("opencode_machines", title, True, "OpenCode is not installed", affects=affects)
    code, out = host.run("opencode", "machine", "list")
    if code != 0 and "disabled" in out.lower():
        return check("opencode_machines", title, True, "OpenCode's machines are switched off", affects=affects)
    if code != 0:
        # RULE: a machine list that fails is named as unchecked
        detail = f"could not check: `opencode machine list` ended with {code}"
        fix = "Run `opencode machine list` yourself and remove any machine it names"
        return check("opencode_machines", title, False, detail, affects=affects, fix=fix)
    listed = [line for line in out.splitlines() if line.strip()]
    # RULE: a machine of opencodes own is named as a second way in
    detail = f"OpenCode lists {len(listed)} machines of its own" if listed else "OpenCode lists no machines"
    fix = "Remove each with `opencode machine remove <name>`; the hub pairs devices itself"
    return check("opencode_machines", title, not listed, detail, affects=affects, fix=fix)
