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
from pathlib import Path

import psutil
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


CHAIN = """
import subprocess, sys, time
named, left = sys.argv[1], int(sys.argv[2])
open("/proc/self/comm", "w").write(named)
if left:
    subprocess.Popen([sys.executable, "-c", sys.argv[3], named, str(left - 1), sys.argv[3]])
else:
    print(flush=True)
time.sleep(30)
"""


def chain(depth):
    """Processes named cvtestnamed, `depth` deep, each under the one before; their pids, top first."""
    top = subprocess.Popen([sys.executable, "-c", CHAIN, "cvtestnamed", str(depth - 1), CHAIN], stdout=subprocess.PIPE)
    top.stdout.readline()  # the last one is up and named
    pids = [top.pid]
    for _ in range(depth - 1):
        pids.append(next(iter(psutil.Process(pids[-1]).children())).pid)
    return top, pids


def test_the_nearest_wanted_process_above_is_found_with_its_start():
    top, (only,) = chain(1)
    try:
        assert lineage.nearest(only, {only}.__contains__) == (only, lineage.start_ticks(only), False)
        assert lineage.nearest(only, lambda pid: False) is None
    finally:
        top.kill()
        top.wait()


def test_a_wanted_process_under_another_wanted_one_is_nested():
    top, (outer, inner) = chain(2)
    try:
        assert lineage.nearest(inner, {outer, inner}.__contains__) == (inner, lineage.start_ticks(inner), True)
        assert lineage.nearest(inner, {inner}.__contains__) == (inner, lineage.start_ticks(inner), False)
    finally:
        psutil.Process(inner).kill()
        top.kill()
        top.wait()


def test_a_process_is_named_by_its_program_file_not_its_short_name():
    top, (only,) = chain(1)  # it calls itself cvtestnamed
    try:
        assert lineage.program(only) == Path(sys.executable).resolve()
        assert lineage.program(2**22 + 7) is None
        assert lineage.program_id(only) == lineage.file_id(Path(sys.executable))
        assert lineage.program_id(2**22 + 7) is None
        assert lineage.file_id(Path("/no/such/file")) is None
    finally:
        top.kill()
        top.wait()


def test_without_the_kernels_word_on_the_sender_no_report_is_taken(monkeypatch):
    left, right = socket.socketpair()
    with left, right:
        assert lineage.peer_pid(left) == os.getpid()
        monkeypatch.delattr(socket, "SO_PEERCRED")
        assert lineage.peer_pid(left) is None
