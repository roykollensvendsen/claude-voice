"""The lock that makes steps changing uv's files take turns, tried with real locks.

Each test holds the lock from two places at once, as two steps would, in a fresh folder.
A short limit is passed in, and waiting is real: nothing here patches the clock or sleep.
"""

import re
import stat
import sys
import threading
import time

import pytest

from claude_voice import uvlock

real_locks = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no flock; nothing is locked there")


@real_locks
def test_a_second_step_waits_for_the_first_and_then_takes_its_turn(tmp_path):
    lock = tmp_path / "uv.lock"
    order, holding = [], threading.Event()

    def first():
        with uvlock.held(lock, 1):
            order.append("first in")
            holding.set()
            time.sleep(0.3)
            order.append("first out")

    other = threading.Thread(target=first)
    other.start()
    assert holding.wait(5)
    with uvlock.held(lock, 5):
        order.append("second in")
    other.join()
    assert order == ["first in", "first out", "second in"]


@real_locks
def test_a_step_that_would_wait_past_its_limit_gives_up_and_says_why(tmp_path):
    lock = tmp_path / "uv.lock"
    with uvlock.held(lock, 1):
        began = time.monotonic()
        with pytest.raises(uvlock.Busy, match=re.escape(f"other uv work held {lock} for more than 0.2 s")):
            with uvlock.held(lock, 0.2):
                pytest.fail("the lock was given twice")
        assert time.monotonic() - began >= 0.2
    with uvlock.held(lock, 0):
        pass  # given back once the first step is done


@real_locks
def test_the_lock_is_made_where_none_was_and_only_the_owner_can_reach_it(tmp_path):
    lock = tmp_path / "new" / "uv.lock"
    with uvlock.held(lock, 0):
        assert stat.S_IMODE(lock.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(lock.stat().st_mode) == 0o600


def test_on_windows_nothing_is_locked_and_no_file_is_made(tmp_path, monkeypatch):
    monkeypatch.setattr(uvlock.sys, "platform", "win32")
    lock = tmp_path / "new" / "uv.lock"
    with uvlock.held(lock, 0), uvlock.held(lock, 0):
        pass
    assert not lock.parent.exists()
