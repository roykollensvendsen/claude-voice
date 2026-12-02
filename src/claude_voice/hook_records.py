"""The door the hooks' records of calls come in by: a Unix socket only the owner can open (#410).

Before Claude Code decides a call, the phone hook sends one line: the session, the call's id,
the tool and the hash of what the call would do. The bridge reads from the kernel which process
sent it, finds the nearest claude process above that one, and keeps the record only when that
process speaks for the session (see denials.Binder). A record is all it takes: never a command,
and the door never answers allow or deny. A line that is too long, or not one JSON object with
those four strings, is dropped.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from claude_voice import boxes, denials, lineage, redact

#: The longest record line taken; a real one is a few hundred bytes.
MAX_LINE = 4096
FIELDS = ("session_id", "tool_use_id", "tool", "hash")
#: How long after its last change a transcript is still read for refusals.
RECENT_SECONDS = 600
TOO_HIDDEN = "too much is hidden to read out; it stays with the manager"


def alive(proc: denials.Proc) -> bool:
    """Whether the claude process that started at `proc.started` still runs."""
    return lineage.start_ticks(proc.pid) == proc.started


class Refusals:
    """Refused calls, from the transcripts, that match a hook's record: the owner's queue."""

    def __init__(
        self,
        projects_dir: Path,
        state_file: Path,
        hash_of: Callable[[str, dict[str, Any]], str],
        launched: Callable[[], dict[str, tuple[str, denials.Proc]]],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.projects_dir, self.launched, self.clock = projects_dir, launched, clock
        self.matcher = denials.Matcher(denials.Binder(alive), hash_of)
        self.reader = denials.Reader(state_file)
        self.queue = denials.Queue()

    def _recent(self) -> list[Path]:
        """Transcripts, a subagent's too, changed lately."""
        since = self.clock() - RECENT_SECONDS
        found = [*self.projects_dir.glob("*/*.jsonl"), *self.projects_dir.glob("*/*/subagents/*.jsonl")]
        return [p for p in found if _changed(p) >= since]

    def scan(self) -> list[denials.Row]:
        """New rows since the last scan."""
        roles = self.launched()
        for session, (_name, proc) in roles.items():
            self.matcher.binder.pin(session, proc)
        rows = []
        for path in self._recent():
            for refusal in self.reader.read(path):
                if self.matcher.row(refusal) and (row := self._row(refusal, roles.get(refusal.session, ("", None))[0])):
                    rows.append(row)
        return rows

    def _row(self, refusal: denials.Refusal, role: str) -> denials.Row | None:
        masked = redact.mask(denials.what(refusal.tool, refusal.input))
        call = self.matcher.hash_of(refusal.tool, refusal.input)
        return self.queue.add(
            refusal.session,
            role,
            refusal.tool,
            call,
            boxes.shown(masked),
            denials.too_hidden(masked, redact.HIDDEN),
        )


def said(row: denials.Row) -> str:
    """A row as news for the voice; what the call would do is quoted as data."""
    who = f"{row.role} ({row.session[:8]})" if row.role else f"session {row.session[:8]}"
    # RULE: a row too masked to read is not read out
    call = TOO_HIDDEN if row.too_hidden else f'"{row.shown}"'
    return f"{row.id}: {who} was refused {row.tool}: {call}. Queued for the owner; nothing waits on it."


def _changed(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


async def serve(matcher: denials.Matcher, path: Path | None) -> asyncio.AbstractServer | None:
    """Listen for records at `path`, in a folder only the owner can open. Where the system
    cannot name a socket's sender (Windows), or there is no place for it, nothing listens."""
    if path is None or sys.platform == "win32" or not hasattr(socket, "SO_PEERCRED"):
        return None
    _clear(path)
    server = await asyncio.start_unix_server(lambda r, w: _take(matcher, r, w), path=str(path), limit=MAX_LINE)
    path.chmod(0o600)  # noqa: ASYNC240 - one quick call as the bridge starts
    return server


def _clear(path: Path) -> None:
    """The socket's folder, made or narrowed to the owner alone before the socket is bound,
    and a socket a stopped bridge left, removed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # RULE: the record socket is bound inside a folder only the owner can open
    path.parent.chmod(0o700)
    path.unlink(missing_ok=True)


async def _take(matcher: denials.Matcher, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """One record line; the same short answer whether it was kept or not."""
    with contextlib.suppress(Exception):
        raw = await asyncio.wait_for(reader.readline(), 2)
        keep(matcher, raw, lineage.peer_pid(writer.get_extra_info("socket")))
        writer.write(b"ok\n")
        await writer.drain()
    writer.close()


def keep(matcher: denials.Matcher, raw: bytes, sender: int | None) -> bool:
    """Keep one record line from process `sender`, as the kernel named it; whether it was kept."""
    record = parse(raw)
    if record is None or sender is None:
        return False
    found = lineage.nearest(sender, "claude")
    # RULE: a socket peer with no claude ancestor is dropped
    proc = denials.Proc(found[0], found[1]) if found else None
    return matcher.record(record, proc, nested=bool(found and found[2]))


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
