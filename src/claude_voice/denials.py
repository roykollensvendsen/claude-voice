"""Refusals read from a session's transcript (never-blocked-v1, N2's transcript path, #410).

In dontAsk mode Claude Code refuses a call that would prompt, and no hook hears the refusal:
#410's proof showed PermissionRequest stays silent. The refusal is written into the session's
transcript instead, as an error result whose text starts "Permission to use <tool> has been
denied", answering the call by its tool_use_id.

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
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: The start of the text Claude Code writes as the result of a call it refused.
REFUSED = re.compile(r"Permission to use (\S+) has been denied")
#: Refused calls remembered, transcripts with a kept place, and calls waiting for their result.
KEPT = 2000


@dataclass(frozen=True)
class Refusal:
    session: str
    tool_use_id: str
    tool: str
    input: dict[str, Any]
    uuid: str  # the transcript line that holds the refusal


@dataclass
class _State:
    offsets: dict[str, int] = field(default_factory=dict)
    seen: list[str] = field(default_factory=list)
    calls: dict[str, list[Any]] = field(default_factory=dict)  # tool_use_id -> [tool, input]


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
        part.write_text(json.dumps(state.__dict__), encoding="utf-8")
        os.replace(part, self.file)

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
                found += self._take(block, session, str(line.get("uuid") or ""))
        self._save()
        return found

    def _take(self, block: dict[str, Any], session: str, uuid: str) -> list[Refusal]:
        calls = self.state.calls
        if block.get("type") == "tool_use":
            calls[str(block.get("id"))] = [str(block.get("name")), block.get("input") or {}]
            return []
        if block.get("type") != "tool_result" or not block.get("is_error"):
            return []
        refused = REFUSED.match(_text(block))
        tool_use_id = str(block.get("tool_use_id"))
        # RULE: each refused call is given once by its tool_use_id
        if not refused or tool_use_id in self.state.seen or tool_use_id not in calls:
            return []
        self.state.seen.append(tool_use_id)
        tool, given = calls.pop(tool_use_id)
        return [Refusal(session, tool_use_id, tool, given, uuid)]
