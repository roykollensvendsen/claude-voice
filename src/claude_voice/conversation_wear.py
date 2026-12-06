"""How worn a role's conversation is: how often it was compacted, and when it began (#617).

The manager wakes a role in its old conversation for work on the role's own branch, and starts
it fresh for new work. It also starts it fresh when the old conversation was compacted twice or
is more than a day old, since by then too much of it is a summary. Both facts are read from the
transcript Claude Code wrote, as a plain file, never from what the session says of itself.
"""

from __future__ import annotations

import contextlib
import json
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import transcript_files

#: How many compactions a conversation may have had and still be woken.
MOST_COMPACTIONS = 1
#: How old, in seconds, a conversation may be and still be woken.
OLDEST = 24 * 3600.0


@dataclass(frozen=True)
class Wear:
    """What the transcript shows: its compactions, and when its first turn was written."""

    compactions: int
    started: float | None  # seconds since the epoch; None when the first time can't be read

    def fresh_start(self, now: float) -> str | None:
        """Why the conversation should be started fresh rather than woken, or None to wake it."""
        # RULE: a conversation compacted twice is started fresh
        if self.compactions > MOST_COMPACTIONS:
            return f"the conversation was compacted {self.compactions} times"
        # RULE: a conversation whose start cannot be read is started fresh
        if self.started is None:
            return "the conversation's age cannot be read from its transcript"
        # RULE: a conversation more than a day old is started fresh
        if now - self.started > OLDEST:
            return "the conversation is more than a day old"
        return None


def read(projects: Path, folder: str, conversation: str) -> Wear | None:
    """The wear of `conversation`, held in `folder`, or None when its transcript is missing or
    is not a plain file. A line that is not a JSON object is skipped."""
    path = transcript_files.transcript_path(projects, folder, conversation)
    try:
        # RULE: a transcript that is not a plain file is not read
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        with path.open(encoding="utf-8") as lines:
            entries = [entry for entry in map(_entry, lines) if entry]
    except OSError:
        return None
    # RULE: only compact boundaries are counted
    compactions = sum(1 for e in entries if e.get("type") == "system" and e.get("subtype") == "compact_boundary")
    first = next((e["timestamp"] for e in entries if "timestamp" in e), None)
    return Wear(compactions=compactions, started=_when(first))


def _entry(line: str) -> dict[str, Any]:
    """One transcript line as an object; {} for a line that is not a JSON object."""
    with contextlib.suppress(ValueError):
        found = json.loads(line)
        if isinstance(found, dict):
            return found
    return {}


def _when(stamp: Any) -> float | None:
    """The first turn's time; a missing or unreadable one is None, never a later turn's time."""
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return None
