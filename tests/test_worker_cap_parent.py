"""The worker cap asks the kernel for a process's parent."""

import os

import psutil

from claude_voice import worker_cap


def test_a_running_process_has_its_parent_from_the_kernel():
    assert worker_cap._parent(os.getpid()) == os.getppid()


def test_a_process_that_is_gone_has_no_parent(monkeypatch):
    def gone(pid):
        raise psutil.NoSuchProcess(pid)

    monkeypatch.setattr(worker_cap.psutil, "Process", gone)
    assert worker_cap._parent(4242) is None
