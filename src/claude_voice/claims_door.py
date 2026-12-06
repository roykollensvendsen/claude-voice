"""The local door through which a role claims or releases an issue (issue claims v1 c1, #614).

A call from a terminal session through the voice connector reaches the bridge with no word of
which session made it. So claims come through a Unix socket instead, in a folder only the owner
can open. The kernel names the caller's process (SO_PEERCRED). The bridge finds the nearest
Claude Code above it and accepts the caller only when that process is one the bridge launched as
a role, as its own record of the role says. The holder is that role's name, never a name the
caller sends, so no role can claim or release in another's name. A caller bound to no launched
role is refused.

One JSON line in, one JSON line out: {"do": "claim"|"release", "repo", "issue", "files"}, and
{"ok", "say"}. A launched role the org file marks as manager may also send {"do": "free", "repo",
"issue", "reason"} to let go of any role's claim; the reason is logged with the manager's name.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from collections.abc import Callable, Iterable
from contextlib import suppress
from pathlib import Path
from typing import Any

from . import claims, denials, lineage, org

MAX_LINE = 4096
ASK_SECONDS = 5.0

NOT_BOUND = (
    "Refused: this process is not a role the bridge started, so it can hold no claim."
    " A role brought back with cv up is known again once the bridge can prove its new process."
    " If that fails, start it fresh with start_role, or its claim lapses after two hours without movement."
)
NO_BRIDGE = "No bridge is listening for claims here; is it running on this machine?"
NO_DOOR_HERE = "Claims are not available on Windows: this system cannot name the process that asks."
MALFORMED = "Refused: a request is one line of JSON with do, repo, issue and an optional files list."
NOT_MANAGER = "Refused: only a role the org file marks as manager frees another role's claim."


def identify(
    pid: int | None,
    is_claude: Callable[[int], bool],
    roles: Callable[[], Iterable[tuple[str, denials.Proc]]],
) -> str | None:
    """The launched role the process `pid` belongs to, or None."""
    found = lineage.nearest(pid, is_claude) if pid else None
    # RULE: a call from a process bound to no launched role is refused
    if found is None or found[2]:
        return None
    proc = denials.Proc(found[0], found[1])
    return next((name for name, held in roles() if held == proc), None)


def is_manager(chart: org.Chart, names: Iterable[str]) -> bool:
    """Whether a launched role answering to `names` holds a role the org file codes as manager."""
    role = chart.place(None, names).role
    # RULE: a launched role manages claims only where the org file codes its role as manager
    return role is not None and role.code == "manager"


def _free(book: claims.Claims, role: str, request: dict[str, Any], manages: Callable[[str], bool]) -> dict[str, Any]:
    """A manager role lets go of any role's claim, with a reason."""
    # RULE: only a launched manager role frees another role's claim
    if not manages(role):
        return {"ok": False, "say": NOT_MANAGER}
    repo, issue, reason = request["repo"], request["issue"], request["reason"]
    if not isinstance(reason, str):
        raise TypeError("a reason is words")
    gone = book.release_by_owner(repo, issue, reason, by=role)
    return {"ok": gone, "say": f"{repo}#{issue} is free again." if gone else f"Nobody holds {repo}#{issue}."}


def _nobody(_old: str, _line: str) -> None:
    return None


def answer(
    book: claims.Claims,
    role: str | None,
    raw: bytes,
    manages: Callable[[str], bool] = lambda _role: False,
    tell: Callable[[str, str], None] = _nobody,
) -> dict[str, Any]:
    """What the door says to one request from `role`, as the door proved it. `manages(role)` says
    whether the org file marks that launched role as manager; `tell(old, line)` gives the old
    holder of a lapsed claim the one line it is told when the claim is taken over."""
    if role is None:
        return {"ok": False, "say": NOT_BOUND}
    try:
        request = json.loads(raw)
        do, repo, issue = request["do"], request["repo"], request["issue"]
        if do == "free":
            return _free(book, role, request, manages)
        files = request.get("files", [])
        if do not in ("claim", "release") or not isinstance(files, list):
            raise ValueError(do)
        # RULE: a claim or release in another role's name is impossible
        holder = role
        if do == "release":
            gone = book.release(repo, issue, holder)
            return {"ok": gone, "say": f"{repo}#{issue} released." if gone else f"{holder} holds no {repo}#{issue}."}
        won = book.take(repo, issue, holder, files)
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"ok": False, "say": MALFORMED}
    if won.told:
        # RULE: only the old holder of a lapsed claim is told it was taken over
        tell(*won.told)
    return {"ok": won.won, "say": won.say}


async def serve(
    book: claims.Claims,
    path: Path | None,
    who: Callable[[int | None], str | None],
    manages: Callable[[str], bool] = lambda _role: False,
    tell: Callable[[str, str], None] = _nobody,
) -> asyncio.AbstractServer | None:
    """Listen for claims at `path`, in a folder only the owner can open. Where the system cannot
    name a socket's sender (Windows), or there is no place for it, nothing listens."""
    if path is None or sys.platform == "win32" or not hasattr(socket, "SO_PEERCRED"):
        return None
    _clear(path)
    server = await asyncio.start_unix_server(
        lambda r, w: _take(book, who, (manages, tell), r, w), path=str(path), limit=MAX_LINE
    )
    path.chmod(0o600)  # noqa: ASYNC240 - one quick call as the bridge starts
    return server


def _clear(path: Path) -> None:
    """The socket's folder, open to the owner alone, with no old socket left in it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    path.unlink(missing_ok=True)


async def _take(
    book: claims.Claims,
    who: Callable[[int | None], str | None],
    hooks: tuple[Callable[[str], bool], Callable[[str, str], None]],
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    """Answer one caller; `hooks` is the bridge's (manages, tell)."""
    with suppress(Exception):
        raw = await asyncio.wait_for(reader.readline(), 2)
        role = await asyncio.to_thread(who, lineage.peer_pid(writer.get_extra_info("socket")))
        said = await asyncio.to_thread(answer, book, role, raw, *hooks)
        writer.write((json.dumps(said) + "\n").encode())
        await writer.drain()
    writer.close()


def ask(path: Path, request: dict[str, Any]) -> dict[str, Any]:
    """Send one request to the bridge's door and read its answer: the client side, for cv."""
    if sys.platform == "win32":
        return {"ok": False, "say": NO_DOOR_HERE}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as line:
            line.settimeout(ASK_SECONDS)
            line.connect(str(path))
            line.sendall((json.dumps(request) + "\n").encode())
            got = b""
            while not got.endswith(b"\n") and len(got) < MAX_LINE:
                part = line.recv(MAX_LINE)
                if not part:
                    break
                got += part
        said = json.loads(got)
        return {"ok": bool(said["ok"]), "say": str(said["say"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"ok": False, "say": NO_BRIDGE}
