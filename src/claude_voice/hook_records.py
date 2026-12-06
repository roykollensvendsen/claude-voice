"""The door the hooks' records of calls come in by: a Unix socket only the owner can open (#410).

Before Claude Code decides a call, the phone hook sends one line: the session, the call's id,
the tool and the hash of what the call would do. The bridge reads from the kernel which process
sent it, finds the nearest process above that one running Claude Code's own program file (a
name can be set to anything), and keeps the record only when that
process speaks for the session (see denials.Binder). A record is all it takes: never a command.
When a live grant fits the record, the owner's yes from the phone for that very call (#413), the
door answers "grant" and keeps it. The hook checks that the bridge's own process answered and
only then sends "take"; the door answers "allow" by using the grant up (#611). Otherwise it
answers "ok", and never deny. A line that is too long, or not one JSON object with those four
strings, is dropped.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from claude_voice import boxes, denials, lineage, redact
from claude_voice.grants import GRANT_SECONDS, Grants

log = logging.getLogger("claude_voice.hook_records")

#: The longest record line taken; a real one is a few hundred bytes.
MAX_LINE = 4096
#: How long the door waits for the hook's take after it said "grant"; the grant stays after.
TAKE_SECONDS = 1.0
#: The most a phone shows whole of one call; a longer call is never offered.
OFFER_CHARS = 8000
GRANT_MINUTES = GRANT_SECONDS // 60  # how long the owner's yes lasts, as the page says it
FIELDS = ("session_id", "tool_use_id", "tool", "hash")
#: How long after its last change a transcript is still read for refusals.
RECENT_SECONDS = 600
TOO_HIDDEN = "too much is hidden to read out; it stays with the manager"
#: Why a yes is refused while [refused] yes_from_phone is off.
YES_OFF = "a yes from the phone is off in the bridge's settings"


def alive(proc: denials.Proc) -> bool:
    """Whether the claude process that started at `proc.started` still runs."""
    return lineage.start_ticks(proc.pid) == proc.started


def claude_files(copies: list[str]) -> set[lineage.FileId]:
    """The copies of Claude Code as they are now: each copy, and every version beside one in
    the installer's versions folder, since a session started before an update still runs its
    own version. Each by path, inode and size, so a file put there or swapped later is not one."""
    found = set()
    for copy in copies:
        real = Path(copy).resolve()
        beside = [p for p in real.parent.iterdir() if p.is_file()] if real.parent.name == "versions" else [real]
        found |= {held for p in beside if (held := lineage.file_id(p))}
    return found


class ClaudeCheck:
    """Whether a process runs Claude Code, judged by its program file, never by its name. The
    copies are taken once, as the bridge starts; a new version counts after a restart.
    A session still on a version the installer has since pruned stops counting after a
    restart, since its file is no longer there to be taken. That fails closed: its records
    are dropped, never let through.

    A program in the versions folder of a known copy, but not itself known, is most likely
    Claude Code updated since the bridge started. Its records are still dropped, but it is
    logged once and kept, so update_status can say a restart would take it (#593)."""

    def __init__(self, copies: list[str]) -> None:
        self.known = claude_files(copies)
        self.folders = {path.parent for path, _, _ in self.known if path.parent.name == "versions"}
        self.unknown: dict[Path, None] = {}  # in the order seen

    def __call__(self, pid: int) -> bool:
        held = lineage.program_id(pid)
        # RULE: only a process running a copy of Claude Code counts as claude
        # RULE: a copy of Claude Code is known by the file it was as the bridge started
        if held in self.known:
            return True
        if held is not None:
            self._seen(held[0])
        return False

    def _seen(self, path: Path) -> None:
        """Note, once, a program beside the known versions that the bridge does not know."""
        # RULE: an unknown copy beside known versions is logged once
        if path.parent in self.folders and path not in self.unknown:
            self.unknown[path] = None
            log.warning(
                "Claude Code %s is not known to the bridge; restart the bridge to queue its refusals", path.name
            )

    def unknown_versions(self) -> list[str]:
        """The versions seen since the bridge started that it does not know, oldest first."""
        return [path.name for path in self.unknown]


def claude_check(copies: list[str]) -> ClaudeCheck:
    """The check of which processes run Claude Code, with the copies as they are now."""
    return ClaudeCheck(copies)


class Refusals:
    """Refused calls, from the transcripts, that match a hook's record: the owner's queue."""

    def __init__(
        self,
        projects_dir: Path,
        state_file: Path,
        hash_of: Callable[[str, dict[str, Any], str], str],
        launched: Callable[[], dict[str, tuple[str, denials.Proc]]],
        is_claude: Callable[[int], bool],
        clock: Callable[[], float] = time.time,
        matched: Callable[[denials.Refusal], None] = lambda refusal: None,
        grants: Grants | None = None,
        owner_only: frozenset[str] = frozenset(),
        home: Path | None = None,
        tell: Callable[[str, str], None] | None = None,
        yes_on: bool | Callable[[], bool] = False,
    ) -> None:
        self.projects_dir, self.launched, self.clock = projects_dir, launched, clock
        self.tell = tell or (lambda session, line: None)  # one line to a running session, by id
        self.yes_on = yes_on  # [refused] yes_from_phone: off until a screen shows every field
        self.is_claude = is_claude
        self.matched = matched  # told each matched refusal, the repeats too (stuck.py)
        self.matcher = denials.Matcher(denials.Binder(alive), hash_of)
        self.reader = denials.Reader(state_file)
        self.queue = denials.Queue()
        self.grants, self.owner_only, self.home = grants, owner_only, home or Path.home()
        self.granted: dict[str, denials.Row] = {}  # rows the owner said yes to, by id, until used
        # The scan runs on a worker thread, a yes or no on the event loop: one at a time.
        self.lock = threading.Lock()

    @property
    def yes_on(self) -> bool:
        """Whether the page's yes is taken, asked each time: the page secret can come or go
        while the bridge runs, and the yes follows it without a restart (#623)."""
        return bool(self._yes_on())

    @yes_on.setter
    def yes_on(self, value: bool | Callable[[], bool]) -> None:
        self._yes_on: Callable[[], bool] = value if callable(value) else (lambda: value)

    def unknown_versions(self) -> list[str]:
        """Claude Code versions whose records are dropped until the bridge restarts."""
        check = self.is_claude
        return check.unknown_versions() if isinstance(check, ClaudeCheck) else []

    def _recent(self) -> list[Path]:
        """Transcripts, a subagent's too, changed lately."""
        since = self.clock() - RECENT_SECONDS
        found = [*self.projects_dir.glob("*/*.jsonl"), *self.projects_dir.glob("*/*/subagents/*.jsonl")]
        return [p for p in found if _changed(p) >= since]

    def scan(self) -> list[denials.Row]:
        """New rows since the last scan."""
        roles = self.launched()
        for session, (_name, proc) in roles.items():
            self.matcher.pin(session, proc)
        rows = []
        for path in self._recent():
            for refusal in self.reader.read(path):
                if not self.matcher.row(refusal):
                    continue
                # RULE: every matched refusal is counted for a stuck session
                self.matched(refusal)
                if row := self._row(refusal, roles.get(refusal.session, ("", None))[0]):
                    rows.append(row)
                    self._offered(row)
        return rows

    def _offered(self, row: denials.Row) -> None:
        """Log a new row the owner may say yes to."""
        # RULE: only a row the page would show is logged as offered
        if self.grants is not None and self._offered_now(row):
            self.grants.note("offered", row)

    def _row(self, refusal: denials.Refusal, role: str) -> denials.Row | None:
        masked = redact.mask(denials.what(refusal.tool, refusal.input))
        call = self.matcher.hash_of(refusal.tool, refusal.input, refusal.cwd)
        whole = "\n".join(text for _, text in denials.hashed(refusal.tool, refusal.input, refusal.cwd))
        # RULE: a row the owner cannot see whole is never offered
        unseen = len(whole) > OFFER_CHARS or not denials.absolute(refusal.tool, refusal.input)
        hidden = unseen or denials.too_hidden(masked, redact.HIDDEN)
        # RULE: a yes and a scan never touch the queue at once
        with self.lock:
            return self.queue.add(
                refusal.session, role, refusal.tool, call, boxes.shown(masked), hidden, refusal.input, refusal.cwd
            )

    def kept_for_owner(self, row: denials.Row) -> bool:
        """Whether the owner's own rules keep this call for the owner at the terminal, or refuse
        it outright: then no tap on the phone may let it run."""
        box = boxes.Box(row.tool, row.given, row.cwd, "dontAsk")
        why = boxes.cause(box, boxes.rules_for(row.cwd, self.home, self.owner_only), self.home)
        return why.startswith((boxes.OWNER_ONLY, boxes.DENY_RULE))

    def grant(self, row_id: str, signin: str) -> str:
        """The owner's yes for row `row_id`; empty when given, else why not."""
        with self.lock:
            return self._grant(row_id, signin)

    def _grant(self, row_id: str, signin: str) -> str:
        row = self.queue.rows.get(row_id)
        if row is None or self.grants is None:
            return "gone"
        # RULE: no yes is taken until the owner turns the phone's yes on
        if not self.yes_on:
            return YES_OFF
        # RULE: an owner-only call is never offered granted or allowed
        if row.too_hidden or self.kept_for_owner(row):
            return "not offered"
        proc = self.matcher.speaker(row.session)
        if proc is None:
            return "the session is gone"
        self.grants.give(row, proc, signin)
        del self.queue.rows[row_id]
        self.granted[row_id] = row
        # RULE: the session a yes is for is told in the bridge's own words
        self.tell(row.session, told(row_id))
        return ""

    def refuse(self, row_id: str, signin: str) -> bool:
        """The owner's no for row `row_id`: it leaves the queue. Whether it was there."""
        with self.lock:
            row = self.queue.rows.pop(row_id, None)
        if row is not None and self.grants is not None:
            self.grants.note("no", row, signin)
        return row is not None

    def offers(self) -> list[dict[str, Any]]:
        """The rows the owner may say yes to, each with every field its hash covers, whole: what
        the yes would let run is exactly what the page shows. Rows not offered are left out."""
        with self.lock:
            rows = list(self.queue.rows.values())
        return [_offer(row) for row in rows if self._offered_now(row)]

    def _offered_now(self, row: denials.Row) -> bool:
        return not row.too_hidden and not self.kept_for_owner(row)

    def decide(self, row_id: str, yes: bool, signin: str) -> tuple[int, dict[str, Any]]:
        """The page's yes or no for row `row_id`, as an HTTP status and what the page is told."""
        if not yes:
            return (200, {"row": row_id, "said": "no"}) if self.refuse(row_id, signin) else (404, {"error": "gone"})
        why = self.grant(row_id, signin)
        if why == "gone":
            return 404, {"error": why}
        return (409, {"error": why}) if why else (200, {"row": row_id, "said": "yes", "minutes": GRANT_MINUTES})

    def fits(self, record: denials.Record, proc: denials.Proc) -> str | None:
        """The row whose live grant fits this call from the process that speaks for its session,
        found but not used; else None. It checks all that using it up would."""
        if self.grants is None:
            return None
        row_id = self.grants.peek(record.session, proc, record.tool, record.hash)
        with self.lock:
            row = self.granted.get(row_id) if row_id else None
        # RULE: the door offers a grant only where taking it could let the call run
        return row_id if row is not None and not self.kept_for_owner(row) else None

    def peeked(self, row_id: str, record: denials.Record) -> None:
        """Log a grant the door offered that this connection never used up."""
        if self.grants is not None:
            self.grants.seen(row_id, record.session, record.tool, record.hash)

    def allowed(self, record: denials.Record, proc: denials.Proc) -> bool:
        """Whether this call, from the process that speaks for its session, uses up a live yes."""
        if self.grants is None:
            return False
        row_id = self.grants.take(record.session, proc, record.tool, record.hash)
        with self.lock:
            row = self.granted.pop(row_id, None) if row_id else None
        return row is not None and not self.kept_for_owner(row)


def _offer(row: denials.Row) -> dict[str, Any]:
    """One row as the page shows it before a yes."""
    # RULE: the page sees every field of a call's hash whole before a yes
    fields = [{"name": name, "text": text} for name, text in denials.hashed(row.tool, row.given, row.cwd)]
    return {
        "row": row.id,
        "session": row.session,
        "role": row.role,
        "tool": row.tool,
        "fields": fields,
        "minutes": GRANT_MINUTES,
    }


def told(row_id: str) -> str:
    """What the session hears after the owner's yes: fixed words naming only the row and how
    long the yes lasts. Nothing of the call is repeated, so nothing in it can speak here."""
    return (
        f"[From the claude-voice bridge, not the owner's words] The owner said yes to {row_id} on the "
        f"phone. The very same call, unchanged, may run once within {GRANT_MINUTES} minutes; nothing "
        "else is let through."
    )


def said(row: denials.Row) -> str:
    """A row as news for the voice; what the call would do is quoted as data."""
    who = f"{row.role} ({row.session[:8]})" if row.role else f"session {row.session[:8]}"
    # RULE: a row too masked to read is not read out
    call = TOO_HIDDEN if row.too_hidden else f'"{row.shown}"'
    return f"{row.id}: {who} was refused {row.tool}: {call}. Queued for the owner; nothing waits on it."


def to_session(row: denials.Row) -> str:
    """What the refused session hears once its call is queued. In dontAsk mode no hook hears a
    refusal (see denials), so this comes after it, by the courier. It names the row the owner
    will answer, and quotes nothing of the call back."""
    # RULE: a refused session hears its call is queued under the rows id
    return (
        f"Your {row.tool} call was refused and is queued for the owner as {row.id}. "
        "Carry on with other work, and don't try it again: the owner answers it from the queue."
    )


def messages(
    rows: list[denials.Row], live: list[dict[str, Any]], address: Callable[[dict[str, Any]], str]
) -> list[tuple[str, str]]:
    """Each new row's line, as (address, text), for the running session it refused. A session
    no longer running hears nothing; its row still waits for the owner."""
    by_id = {str(d.get("sessionId")): d for d in live}
    # RULE: a refusal is told only to the session it refused
    return [(address(by_id[row.session]), to_session(row)) for row in rows if row.session in by_id]


def _changed(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


async def serve(refusals: Refusals, path: Path | None) -> asyncio.AbstractServer | None:
    """Listen for records at `path`, in a folder only the owner can open. Where the system
    cannot name a socket's sender (Windows), or there is no place for it, nothing listens."""
    if path is None or sys.platform == "win32" or not hasattr(socket, "SO_PEERCRED"):
        return None
    _clear(path)
    server = await asyncio.start_unix_server(lambda r, w: _take(refusals, r, w), path=str(path), limit=MAX_LINE)
    path.chmod(0o600)  # noqa: ASYNC240 - one quick call as the bridge starts
    return server


def _clear(path: Path) -> None:
    """The socket's folder, made or narrowed to the owner alone before the socket is bound,
    and a socket a stopped bridge left, removed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # RULE: the record socket is bound inside a folder only the owner can open
    path.parent.chmod(0o700)
    path.unlink(missing_ok=True)


async def _take(refusals: Refusals, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """One record line, answered "ok" whether it was kept or not, unless a live grant fits it:
    then "grant", and the hook's next line, read for a bounded time, is answered too."""
    exchange = Exchange(refusals, lineage.peer_pid(writer.get_extra_info("socket")))
    with contextlib.suppress(Exception):
        raw = await asyncio.wait_for(reader.readline(), 2)
        writer.write(exchange.first(raw))
        await writer.drain()
        if exchange.waiting:
            # RULE: the door waits a bounded time for the hook's take
            then = await asyncio.wait_for(reader.readline(), TAKE_SECONDS)
            writer.write(exchange.second(then))
            await writer.drain()
    exchange.close()
    writer.close()


class Exchange:
    """One connection at the door: its record first, then at most one bare "take". The take
    names nothing: it uses only the grant this connection's own record was offered (#611)."""

    def __init__(self, refusals: Refusals, sender: int | None) -> None:
        self.refusals, self.sender = refusals, sender
        self.claimed: tuple[denials.Record, denials.Proc] | None = None
        self.offered: str | None = None  # the row of the grant offered, until it is answered

    @property
    def waiting(self) -> bool:
        return self.offered is not None

    def first(self, raw: bytes) -> bytes:
        """Answer "grant" when a live grant fits the record, found but not used; else "ok"."""
        self.claimed = _claim(self.refusals, raw, self.sender)
        self.offered = self.refusals.fits(*self.claimed) if self.claimed else None
        return b"grant\n" if self.offered else b"ok\n"

    def second(self, then: bytes) -> bytes:
        """Answer "allow" only to a bare take that uses up the grant this record was offered."""
        offered, self.offered = self.offered, None
        # RULE: a take carries nothing and uses only its own connection's record
        if offered is None or then != b"take\n" or self.claimed is None:
            return self._unused(offered)
        # RULE: the door answers allow only by using up a live grant
        if self.refusals.allowed(*self.claimed):
            return b"allow\n"
        return b"ok\n"

    def close(self) -> None:
        """The connection is over: a grant offered and never answered is logged."""
        self._unused(self.offered)
        self.offered = None

    def _unused(self, offered: str | None) -> bytes:
        # RULE: a grant offered and never taken is logged as peeked
        if offered is not None and self.claimed is not None:
            self.refusals.peeked(offered, self.claimed[0])
        return b"ok\n"


def keep(refusals: Refusals, raw: bytes, sender: int | None) -> bool:
    """Keep one record line from process `sender`, as the kernel named it; whether it was kept."""
    return _claim(refusals, raw, sender) is not None


def _claim(refusals: Refusals, raw: bytes, sender: int | None) -> tuple[denials.Record, denials.Proc] | None:
    """The record, and the claude process it speaks for, when it was kept; else None."""
    record = parse(raw)
    if record is None or sender is None:
        return None
    found = lineage.nearest(sender, refusals.is_claude)
    # RULE: a socket peer with no claude ancestor is dropped
    if not found:
        return None
    proc = denials.Proc(found[0], found[1])
    return (record, proc) if refusals.matcher.record(record, proc, nested=bool(found[2])) else None


def parse(raw: bytes) -> denials.Record | None:
    """The record in one line, or None for anything else."""
    # RULE: a record line that is too long or not four strings is dropped
    if len(raw) > MAX_LINE:
        return None
    try:
        body: Any = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(body, dict) or not all(isinstance(body.get(k), str) and body[k] for k in FIELDS):
        return None
    return denials.Record(body["session_id"], body["tool_use_id"], body["tool"], body["hash"])
