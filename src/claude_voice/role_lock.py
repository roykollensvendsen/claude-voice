"""One lock per role, shared by every way a role starts: the bridge's start_role and `cv up`.

`cv up` runs as its own process and start_role runs inside the bridge, so a lock held in one
process could not keep the other out. This is an open file under the bridge's state folder,
locked with flock, so the kernel decides who holds it and a killed holder lets go by itself.

On Windows, which has no flock, nothing is locked; roles start only on Linux and macOS.
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Iterator
from pathlib import Path

#: The bridge's state folder, under the home.
STATE = Path(".local/state/claude-voice")


class Busy(Exception):
    """Another start of the same role holds the lock."""


def path(home: Path, role: str) -> Path:
    """The role's lock file."""
    return home / STATE / "locks" / f"start-{role}.lock"


@contextlib.contextmanager
def held(home: Path, role: str) -> Iterator[None]:
    """Hold the role's start lock for the block, or raise Busy at once if another start holds it."""
    if sys.platform == "win32":
        yield
        return
    import fcntl

    file = path(home, role)
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        # RULE: the role's start lock is never opened through a link
        lock = os.open(file, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise Busy(f"the start lock of {role} could not be taken: {exc.strerror}") from None
    try:
        try:
            # RULE: a role start goes ahead only while it holds the role's lock
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy(f"another start of {role} is under way") from None
        yield
    finally:
        os.close(lock)  # closing it lets go of the lock
