"""Refusals read from a session's transcript (never-blocked-v1, N2's transcript path, #410).

In dontAsk mode Claude Code refuses a call that would prompt, and no hook hears the refusal:
#410's proof showed PermissionRequest stays silent. The refusal is written into the session's
transcript instead, as an error result whose text starts "Permission to use <tool> has been
denied", answering the call by its tool_use_id. In auto mode the classifier's refusal is written
the same way, with its own opening (#411). Claude Code also offers a PermissionDenied hook for
those, but the transcript already holds them, so no second entry point is needed.

The reader finds those refusals and pairs each with the call it refused. It keeps its place in
each transcript by offset and reads only whole lines added since, so a half-written last line
waits for its end. It gives each refused call once, by its tool_use_id, across rereads and
restarts. A transcript that got shorter was cut or replaced, and is read from its start.

The session a refusal belongs to is the one the transcript's file names, never an id written
inside a line: a line whose own session id differs from its file's is dropped. A subagent's
transcript, `<session>/subagents/agent-*.jsonl`, counts under the session that started it.

A refusal found here is not yet a row for the owner. Any session can append lines to a
transcript, so a row also needs the refused call's own record from the PreToolUse hook (v1.3).
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("claude_voice.denials")

#: The start of the text Claude Code writes as the result of a call it refused: in dontAsk mode
#: or by a deny rule, and by auto mode's classifier. The classifier's reason after it is never kept.
# RULE: an auto mode refusal is read like any other
AUTO_MODE = "Permission for this action was denied by the Claude Code auto mode classifier"
REFUSED = re.compile(r"Permission to use (\S+) has been denied|" + re.escape(AUTO_MODE))
#: Refused calls remembered, transcripts with a kept place, and calls waiting for their result.
KEPT = 2000


@dataclass(frozen=True)
class Refusal:
    session: str
    tool_use_id: str
    tool: str
    input: dict[str, Any]
    uuid: str  # the transcript line that holds the refusal
    cwd: str = ""  # the folder the session was in when it made the call


@dataclass
class _State:
    offsets: dict[str, int] = field(default_factory=dict)
    seen: list[str] = field(default_factory=list)
    calls: dict[str, list[Any]] = field(default_factory=dict)  # tool_use_id -> [tool, input, cwd]


def session_of(path: Path) -> str:
    """The session a transcript belongs to: its own name, or for a subagent's, its parent's."""
    if path.parent.name == "subagents":
        return path.parent.parent.name
    return path.stem


def _lines(raw: bytes) -> list[dict[str, Any]]:
    """The turns in a run of whole lines; a line that is not JSON is passed over."""
    found = []
    for text in raw.splitlines():
        try:
            line = json.loads(text)
        except ValueError:
            continue
        if isinstance(line, dict):
            found.append(line)
    return found


def _blocks(line: dict[str, Any]) -> list[dict[str, Any]]:
    content = (line.get("message") or {}).get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _text(block: dict[str, Any]) -> str:
    content = block.get("content")
    if isinstance(content, list):
        return " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    return str(content or "")


class Reader:
    """Finds new refusals in transcripts, keeping its place and what it gave in `state_file`."""

    def __init__(self, state_file: Path) -> None:
        self.file = state_file
        self.state = self._load()

    def _load(self) -> _State:
        try:
            kept = json.loads(self.file.read_text(encoding="utf-8"))
            return _State(dict(kept["offsets"]), list(kept["seen"]), dict(kept["calls"]))
        except (OSError, ValueError, KeyError, TypeError):
            return _State()

    def _save(self) -> None:
        state = self.state
        # RULE: the readers kept state is bounded
        state.seen = state.seen[-KEPT:]
        state.offsets = dict(list(state.offsets.items())[-KEPT:])
        state.calls = dict(list(state.calls.items())[-KEPT:])
        self.file.parent.mkdir(parents=True, exist_ok=True)
        part = self.file.with_name(self.file.name + ".part")
        part.write_text(json.dumps(state.__dict__), encoding="utf-8", newline="")
        part.replace(self.file)

    def _new_bytes(self, path: Path) -> bytes:
        """The whole lines added since the kept place, which moves past them."""
        key = str(path)
        size = path.stat().st_size
        start = self.state.offsets.get(key, 0)
        # RULE: a transcript that was cut or replaced is read from its start
        if size < start:
            start = 0
        with path.open("rb") as f:
            f.seek(start)
            raw = f.read(size - start)
        # RULE: a half-written last line waits for its end
        whole = raw[: raw.rfind(b"\n") + 1]
        self.state.offsets.pop(key, None)
        self.state.offsets[key] = start + len(whole)
        return whole

    def read(self, path: Path) -> list[Refusal]:
        """The refusals in `path` not given before, each with the call it refused."""
        session = session_of(path)
        found = []
        for line in _lines(self._new_bytes(path)):
            # RULE: a line whose session differs from its file is dropped
            if line.get("sessionId") != session:
                continue
            for block in _blocks(line):
                found += self._take(block, session, line)
        self._save()
        return found

    def _take(self, block: dict[str, Any], session: str, line: dict[str, Any]) -> list[Refusal]:
        calls = self.state.calls
        if block.get("type") == "tool_use":
            calls[str(block.get("id"))] = _kept(block, line)
            return []
        if block.get("type") != "tool_result" or not block.get("is_error"):
            return []
        refused = REFUSED.match(_text(block))
        tool_use_id = str(block.get("tool_use_id"))
        # RULE: each refused call is given once by its tool_use_id
        if not refused or tool_use_id in self.state.seen or tool_use_id not in calls:
            return []
        self.state.seen.append(tool_use_id)
        return [_refusal(session, tool_use_id, calls.pop(tool_use_id), line)]


def _kept(block: dict[str, Any], line: dict[str, Any]) -> list[Any]:
    """A call as the reader keeps it until its result: its tool, its input and its folder."""
    # RULE: a call is kept with the folder its session was in
    return [str(block.get("name")), block.get("input") or {}, str(line.get("cwd") or "")]


def _refusal(session: str, tool_use_id: str, kept: list[Any], line: dict[str, Any]) -> Refusal:
    """The refusal of a kept call. A call an older bridge kept has no folder: its hash will not
    match, so it gives no row."""
    tool, given, *where = kept
    return Refusal(session, tool_use_id, tool, given, str(line.get("uuid") or ""), str(where[0]) if where else "")


# -- the hook's own record of a call, and the match that makes a row (v1.3) -----------------


@dataclass(frozen=True)
class Proc:
    """A claude process: its pid, and when it started, so a pid used again is another process."""

    pid: int
    started: str


@dataclass(frozen=True)
class Record:
    """What the PreToolUse hook says of one call, before Claude Code decides it."""

    session: str
    tool_use_id: str
    tool: str
    hash: str


class Binder:
    """Which claude process speaks for which session: one to one (v1.3-c1).

    A role the bridge launched is pinned from its own record. Any other claude process is bound
    by its own first record. A process already bound is never bound to a second session, and a
    session bound to a live process is never taken by another; such a record is dropped, and the
    session gives no rows until its process exits. A claude that runs under another claude is
    never bound. Bindings live in the bridge's memory only, never in a file a session can write.
    """

    def __init__(self, alive: Callable[[Proc], bool]) -> None:
        self.alive = alive
        self.bound: dict[str, Proc] = {}
        self.conflict: set[str] = set()

    def pin(self, session: str, proc: Proc) -> None:
        """Bind a role the bridge launched, from the bridge's own record of it."""
        self.bound[session] = proc

    def _forget_the_gone(self) -> None:
        for session, proc in list(self.bound.items()):
            # RULE: after the bound process exits a new one binds
            if not self.alive(proc):
                del self.bound[session]
                self.conflict.discard(session)

    def claim(self, session: str, proc: Proc | None, nested: bool) -> bool:
        """Whether a record naming `session`, from under claude process `proc`, speaks for it."""
        # RULE: a claude under a claude ancestor is never bound
        if proc is None or nested:
            return False
        self._forget_the_gone()
        owner = self.bound.get(session)
        # RULE: a bound process naming a second id is dropped
        if owner != proc and proc in self.bound.values():
            log.warning("a record for %s came from the claude process of another session", session)
            return False
        # RULE: two processes claiming one id give no row
        if owner is not None and owner != proc:
            self.conflict.add(session)
            log.warning("two live claude processes claim session %s; it gives no rows", session)
            return False
        self.bound[session] = proc
        return session not in self.conflict


class Matcher:
    """Rows for the owner: a refusal in a transcript that matches the hook's own record of the
    call on session, tool_use_id, tool and hash. Each record makes at most one row."""

    def __init__(self, binder: Binder, hash_of: Callable[[str, dict[str, Any], str], str]) -> None:
        self.binder = binder
        self.hash_of = hash_of  # the hook's own hash of a call, so both sides work it out alike
        # by session and call id, so another session's record can never push out the genuine one
        self.records: dict[tuple[str, str], Record] = {}
        # Records come in on the event loop and rows are read on a worker thread: one at a time.
        self.lock = threading.Lock()

    def pin(self, session: str, proc: Proc) -> None:
        """Bind a role the bridge launched, from the bridge's own record of it."""
        with self.lock:
            self.binder.pin(session, proc)

    def speaker(self, session: str) -> Proc | None:
        """The live claude process that speaks for `session` now, if exactly one does."""
        with self.lock:
            self.binder._forget_the_gone()
            if session in self.binder.conflict:
                return None
            return self.binder.bound.get(session)

    def record(self, record: Record, proc: Proc | None, nested: bool) -> bool:
        """Keep a record, when its process speaks for its session; whether it was kept."""
        with self.lock:
            # RULE: a record from outside the sessions own process gives no row
            if not self.binder.claim(record.session, proc, nested):
                return False
            # RULE: a record is kept under its own session and call id
            self.records[(record.session, record.tool_use_id)] = record
            while len(self.records) > KEPT:
                del self.records[next(iter(self.records))]
            return True

    def row(self, refusal: Refusal) -> Refusal | None:
        """The refusal as a row, when the hook recorded that very call; else None. A record
        that comes in after its refusal was read finds nothing: that refusal is never queued."""
        key = (refusal.session, refusal.tool_use_id)
        call = self.hash_of(refusal.tool, refusal.input, refusal.cwd)
        want = Record(refusal.session, refusal.tool_use_id, refusal.tool, call)
        with self.lock:
            # RULE: a refusal with no matching record gives no row
            if self.records.get(key) != want:
                return None
            del self.records[key]
        return refusal


# -- the owner's queue of refused calls: read-only until a grant step exists -----------------


def what(tool: str, given: dict[str, Any]) -> str:
    """The part of a call the owner needs to hear: a command, a file's path, or the input."""
    if tool == "Bash":
        return str(given.get("command") or "")
    if tool in ("Edit", "Write", "Read", "NotebookEdit"):
        return str(given.get("file_path") or given.get("notebook_path") or "")
    return json.dumps(given, sort_keys=True, ensure_ascii=False)


FILE_TOOLS = ("Edit", "Write", "Read", "NotebookEdit")


#: For each tool the hash knows field by field: each field the owner sees, by its input key.
#: "@cwd" is the folder the call runs in; a key ending in "?" is shown as yes or no.
SHOWN: dict[str, list[tuple[str, str]]] = {
    "Bash": [("command", "command"), ("sandbox off", "dangerouslyDisableSandbox?"), ("folder", "@cwd")],
    "Edit": [
        ("file", "file_path"),
        ("replaces", "old_string"),
        ("with", "new_string"),
        ("every match", "replace_all?"),
    ],
    "Write": [("file", "file_path"), ("content", "content")],
}


def _field(given: dict[str, Any], cwd: str, key: str) -> str:
    if key == "@cwd":
        return cwd
    if key.endswith("?"):
        return "yes" if given.get(key[:-1]) else "no"
    return str(given.get(key) or "")


def hashed(tool: str, given: dict[str, Any], cwd: str) -> list[tuple[str, str]]:
    """Every field of a call that its hash covers, named, for the owner to see whole before a
    yes: what is in the hash is on the screen (phone_hook.call_hash). A tool with no entry in
    SHOWN, such as Read or NotebookEdit, is shown as its whole input, as JSON, under one name."""
    if tool not in SHOWN:
        return [("input", json.dumps(given, sort_keys=True, ensure_ascii=False, indent=1))]
    return [(name, _field(given, cwd, key)) for name, key in SHOWN[tool]]


def absolute(tool: str, given: dict[str, Any]) -> bool:
    """Whether a file tool names its file by a whole path; any other tool passes."""
    if tool not in FILE_TOOLS:
        return True
    return str(given.get("file_path") or given.get("notebook_path") or "").startswith("/")


def too_hidden(masked: str, mark: str) -> bool:
    """Whether more than a quarter of a masked text is the mask itself (v1.1 f2)."""
    # RULE: a row more than a quarter masked is not read out
    return masked.count(mark) * len(mark) * 4 > len(masked)


def row_id(number: int) -> str:
    """A row's id. Made here only, so it can move to the bridge's database for grants (b3)."""
    return f"Q{number}"


@dataclass(frozen=True)
class Row:
    id: str
    session: str
    role: str  # the role's name, when the bridge launched it; else empty
    tool: str
    hash: str
    shown: str  # the call as data: masked, on one line, cut short
    too_hidden: bool
    # the call itself, in the bridge's memory only, for the owner's screen and the owner-only check
    given: dict[str, Any] = field(default_factory=dict, compare=False)
    cwd: str = ""


class Queue:
    """The refused calls waiting for the owner, in the bridge's memory: a restart empties it.
    One open row per session, tool and call; at most KEPT rows, the oldest going first."""

    def __init__(self) -> None:
        self.rows: dict[str, Row] = {}
        self.made = 0

    def add(
        self,
        session: str,
        role: str,
        tool: str,
        call: str,
        shown: str,
        hidden: bool,
        given: dict[str, Any] | None = None,
        cwd: str = "",
    ) -> Row | None:
        """A new row, or None when the same call of that session already waits."""
        # RULE: a call already waiting makes no second row
        if any((r.session, r.tool, r.hash) == (session, tool, call) for r in self.rows.values()):
            return None
        self.made += 1
        row = Row(row_id(self.made), session, role, tool, call, shown, hidden, given or {}, cwd)
        self.rows[row.id] = row
        # RULE: the owner queue keeps at most KEPT rows
        while len(self.rows) > KEPT:
            del self.rows[next(iter(self.rows))]
        return row
