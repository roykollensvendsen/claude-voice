"""The one start lock per role that start_role and `cv up` share (#403)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

HOLDER = """
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
print("held", flush=True)
sys.stdin.read()
"""


def _lock(home: Path, role: str) -> Path:
    return home / ".local/state/claude-voice/locks" / f"start-{role}.lock"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no flock; there no start takes a lock")
def test_a_role_start_goes_ahead_only_while_it_holds_the_role_s_lock(tmp_path):
    from claude_voice import role_lock

    lock = _lock(tmp_path, "builder")
    lock.parent.mkdir(parents=True)
    holder = subprocess.Popen(  # noqa: S603 - a list, never a shell
        [sys.executable, "-I", "-c", HOLDER, str(lock)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "held"
        with pytest.raises(role_lock.Busy, match="another start of builder"), role_lock.held(tmp_path, "builder"):
            pass
    finally:
        holder.communicate("")
    with role_lock.held(tmp_path, "builder"):  # free again once the other process let go
        pass


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no flock; there no start takes a lock")
def test_the_role_s_start_lock_file_is_the_owner_s_alone(tmp_path):
    from claude_voice import role_lock

    with role_lock.held(tmp_path, "builder"):
        pass
    assert _lock(tmp_path, "builder").stat().st_mode & 0o777 == 0o600
