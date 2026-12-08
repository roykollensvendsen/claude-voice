"""Claude Code's live session files, written the way Claude Code writes them.

Claude Code keeps one file per running session, named after its process: `<pid>.json`. A test
that stands in for several sessions gives each its own process, so no two files share a name
and every check of the process table sees each one run. The processes are idle children of the
test, started only when asked for and stopped when the test ends.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any


class StandIns:
    """Idle child processes that stand in for running Claude Code sessions, one pid each."""

    def __init__(self) -> None:
        self.children: list[subprocess.Popen[bytes]] = []
        self.named: dict[tuple[Path, str], int] = {}

    def __call__(self, cwd: str | Path | None = None) -> int:
        """The pid of a new idle process, running until the test ends; in `cwd` when given."""
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE, cwd=cwd)
        self.children.append(child)
        return child.pid

    def of(self, live: Path, name: str) -> int:
        """The process the session `name` in `live` runs as: the same one for the whole test."""
        key = (Path(live), name)
        if key not in self.named:
            self.named[key] = self()
        return self.named[key]

    def close(self) -> None:
        for child in self.children:
            child.kill()
            child.wait()
            if child.stdin is not None:
                child.stdin.close()


#: The running test's stand-ins, set by the claude_pid fixture in conftest.
current: StandIns | None = None


def session_pid(live: Path, name: str) -> int:
    """The pid of the stand-in session `name` in `live`, the same each time within one test."""
    if current is None:
        raise RuntimeError("stand-in sessions exist only inside a test")
    return current.of(live, name)


def session_file(live: Path, name: str) -> Path:
    """The live file of the stand-in session `name`, named after its process."""
    return Path(live) / f"{session_pid(live, name)}.json"


def live_session(live: Path, record: dict[str, Any]) -> Path:
    """Write `record` to `live` as Claude Code would: in `<pid>.json`, where pid is the record's."""
    path = Path(live) / f"{record['pid']}.json"
    path.write_text(json.dumps(record), encoding="utf-8", newline="")
    return path
