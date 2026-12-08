"""The one line a safety hook leaves in the bridge's box log when it refuses because it failed.

The session hook and the push guard each load this file by its path, from their own folder,
inside a try of their own: a broken or missing copy costs the line and never the refusal. It
uses the standard library only, and nothing of the bridge's, and it never raises.

The line says when, which session, which hook, and what failed where: the failure's type and
the file and line it was raised at. It never carries the command or anything else the session
sent, so a secret in a command cannot reach the log.
"""

from __future__ import annotations

import json
import os
import traceback
from datetime import UTC, datetime

#: The bridge's box log (boxes.LOG), and the cause the doctor counts.
BOX_LOG = "~/.local/state/claude-voice/boxes.jsonl"
CRASH_CAUSE = "hook-crash"
# RULE: a hook crash line never follows a link
LOG_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)


def where(failed: BaseException) -> str:
    """The file and line a failure was raised at, as `name.py:line`; empty when it has no trace."""
    frames = traceback.extract_tb(failed.__traceback__)
    return f"{os.path.basename(frames[-1].filename)}:{frames[-1].lineno}" if frames else ""


def log_path() -> str:
    """The box log's full path. With no home folder, ~ stays as it is and the path is relative,
    so it raises OSError: a line written there would land in whatever folder the hook ran in."""
    path = os.path.expanduser(BOX_LOG)
    # RULE: a hook crash line with no home folder is skipped
    if not os.path.isabs(path):
        raise OSError("no home folder to put the box log in")
    return path


def write(failed: BaseException, hook: str, session: str) -> None:
    """Add the line for a refusal `hook` gave because of `failed`. Nothing it meets ever raises out
    of it: a log that cannot be written loses the line, and the caller's refusal stands."""
    try:
        line = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "session": session,
            "tool": "Bash",
            "cause": CRASH_CAUSE,
            "kind": type(failed).__name__,
            "hook": hook,
            "where": where(failed),
        }
        path = log_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with os.fdopen(os.open(path, LOG_FLAGS, 0o600), "a", encoding="utf-8", newline="") as out:
            # RULE: a hook crash line is written to the box log
            out.write(json.dumps(line) + "\n")
    except Exception:  # noqa: BLE001, S110 - a line that cannot be written is lost; the refusal stands
        return
