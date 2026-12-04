"""A programme's work list: how many of its items wait for a builder.

The manager keeps the list as a Markdown file in the bridge's state folder, in the form the
night queue already uses: each item is a top-level list line, and the lines indented under it
say what became of it, "lane1: taken 23:55", "done: ...", or "blocked: why". An item with
none of those waits; a blocked one is counted apart, because no builder can take it.

The list is read only inside the state folder (docs/org-chart.md, "Idle builders"): a name
that steps out of it, is absolute, or passes a symlink is refused and never opened.
"""

from __future__ import annotations

import errno
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import safefile

ITEM = re.compile(r"^(?:[-*+]|\d+[.)])\s+\S")  # a list line at the left margin
MARK = re.compile(r"^\s+(?:[\w-]+:\s*)?(taken|done|blocked)\b", re.IGNORECASE)  # an indented line
TAKEN_BY = re.compile(r"^\s+([\w-]+):\s*taken\b", re.IGNORECASE)  # "  b6: taken 10:15"
LARGEST = 1_000_000  # bytes; a list larger than this is read only that far
# "#12", "claude-voice#12" or "owner/claude-voice#12" on an item's own line
ISSUE = re.compile(r"(?<![\w#/.-])(?:([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?))?#(\d+)\b")


class Outside(ValueError):
    """A backlog named outside the state folder; the message says what to write instead."""


@dataclass(frozen=True)
class Counts:
    waiting: int = 0
    blocked: int = 0
    taken: int = field(default=0, compare=False)  # taken and not yet done; read on its own

    def said(self) -> str:
        items = f"{self.waiting} item{'' if self.waiting == 1 else 's'} waiting"
        return f"{items}, {self.blocked} blocked" if self.blocked else items


def count(text: str) -> Counts:
    """How many items in `text` wait, and how many are blocked."""
    marks: list[set[str]] = []
    for line in text.splitlines():
        if ITEM.match(line):
            marks.append(set())
        elif marks and (found := MARK.match(line)):
            marks[-1].add(found.group(1).lower())
    # RULE: an item with no taken or done line under it waits
    open_items = [m for m in marks if not m & {"taken", "done"}]
    # RULE: an item marked blocked counts apart
    blocked = sum(1 for m in open_items if "blocked" in m)
    return Counts(len(open_items) - blocked, blocked, _taken(marks))


def _taken(marks: list[set[str]]) -> int:
    # RULE: an item taken and not done counts as taken
    return sum(1 for m in marks if "taken" in m and "done" not in m)


def taken(text: str) -> set[str]:
    """The codes named on the taken lines of items not yet done, as written: "b6" for
    "  b6: taken 10:15". The caller matches them to role codes exactly."""
    items: list[list[str]] = []  # each item's indented lines
    for line in text.splitlines():
        if ITEM.match(line):
            items.append([])
        elif items:
            items[-1].append(line)
    # RULE: only an item taken and not done names a role at work
    return {code for lines in items if not _done(lines) for code in _takers(lines)}


def free(text: str) -> list[tuple[str | None, int | None]]:
    """The issue each free item names on its own line, as (repository or None, number), or
    (None, None) for an item that names none. An item is free with no taken, done or blocked
    line under it; the lines under it are never read for a number."""
    items: list[tuple[str, set[str]]] = []
    for line in text.splitlines():
        if ITEM.match(line):
            items.append((line, set()))
        elif items and (found := MARK.match(line)):
            items[-1][1].add(found.group(1).lower())
    # RULE: a free item names its issue only on its own line
    named = [ISSUE.search(line) for line, marks in items if not marks]
    return [(m.group(1), int(m.group(2))) if m else (None, None) for m in named]


def _done(lines: list[str]) -> bool:
    return any((m := MARK.match(line)) and m.group(1).lower() == "done" for line in lines)


def _takers(lines: list[str]) -> set[str]:
    return {m.group(1) for line in lines if (m := TAKEN_BY.match(line))}


def path(state: Path, written: str) -> Path:
    """The file `written` names inside `state`; Outside when it would be anywhere else."""
    try:
        # RULE: a backlog is read only inside the state folder
        return safefile.inside(state, written)
    except safefile.Unsafe:
        raise Outside(
            f"backlog {written!r} is outside the state folder {state}; "
            "give a file name inside it, with no '..' and no symlink"
        ) from None


def read(state: Path, written: str) -> Counts:
    """The counts of the list `written` names inside `state`; none when it is not there."""
    return count(text(state, written))


def text(state: Path, written: str) -> str:
    """The list `written` names inside `state`, as text; "" when it is not there."""
    target = path(state, written)
    try:
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return ""
    except OSError as exc:
        if exc.errno == errno.ELOOP:  # it became a symlink after it was looked at
            raise Outside(f"backlog {written!r} is a symlink; give a plain file inside {state}") from None
        raise
    with os.fdopen(fd, "rb") as file:
        return file.read(LARGEST).decode("utf-8", errors="replace")
