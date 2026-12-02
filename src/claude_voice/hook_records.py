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
from pathlib import Path
from typing import Any

from claude_voice import denials, lineage

#: The longest record line taken; a real one is a few hundred bytes.
MAX_LINE = 4096
FIELDS = ("session_id", "tool_use_id", "tool", "hash")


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
