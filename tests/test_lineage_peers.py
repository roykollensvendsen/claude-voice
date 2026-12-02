"""Who sent a record over a Unix socket, and whether it runs under a given process (#410).

The bridge takes a refused call's record only from a process that runs under the session's
own claude process, as the kernel says: the sender's pid comes from the socket, never from the
record, and the ancestor must still be the process that started at the recorded time. These
are the approver's reviewed checks, brought back for the refused-call records.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys

import pytest

from claude_voice import lineage

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc and SO_PEERCRED")


@pytest.fixture
def child():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    yield proc.pid
    proc.kill()
    proc.wait()


def test_a_child_runs_under_its_parent_and_not_the_other_way(child):
    me = os.getpid()
    mine = lineage.start_ticks(me)
    assert lineage.descends(child, me, mine)
    assert lineage.descends(me, me, mine)
    assert not lineage.descends(me, child, lineage.start_ticks(child))


def test_a_dead_or_reused_ancestor_pid_proves_nothing():
    parent = os.getppid()
    assert lineage.descends(os.getpid(), parent, lineage.start_ticks(parent))
    assert not lineage.descends(os.getpid(), parent, "1")  # same pid, another start: reused
    gone = subprocess.Popen(["true"])
    gone.wait()
    assert lineage.start_ticks(gone.pid) is None
    assert not lineage.descends(os.getpid(), gone.pid, "1")


def test_without_the_kernels_word_on_the_sender_no_report_is_taken(monkeypatch):
    left, right = socket.socketpair()
    with left, right:
        assert lineage.peer_pid(left) == os.getpid()
        monkeypatch.delattr(socket, "SO_PEERCRED")
        assert lineage.peer_pid(left) is None
