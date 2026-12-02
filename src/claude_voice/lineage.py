"""Lineage: which process is on the other end of a socket, whose child it is, and which
children the bridge itself started.

Which process sent something over a Unix socket, and whether it runs under another one, is
read from the kernel. Where the system cannot say (Windows, or no /proc), the answer is no.
Every session runs as the same Unix user, so this guards against slips and simple stand-ins.
It is not a wall between users: one user can still look inside its own processes.
"""

from __future__ import annotations

import contextlib
import os
import socket
import struct
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psutil

#: How deep a process tree is walked before giving up; real trees are far shallower.
MAX_DEPTH = 64


def _stat(pid: int) -> list[str] | None:
    """A process's /proc stat fields from its state (field 3) on, or None when it is gone."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    return text[text.rindex(")") + 2 :].split()  # the name in brackets may hold spaces


def start_ticks(pid: int) -> str | None:
    """When a process started, in clock ticks after boot (stat field 22), as Claude Code's
    live file writes it in procStart. A pid used again by a new process has another one."""
    fields = _stat(pid)
    return fields[19] if fields else None


def children_in(folder: str) -> list[int]:
    """The pids of this process's own children that work in `folder`."""
    want = Path(folder).resolve()
    found = []
    for child in psutil.Process().children():
        with contextlib.suppress(psutil.Error, OSError):
            if Path(child.cwd()).resolve() == want:
                found.append(child.pid)
    return found


def descends(pid: int, ancestor: int, started: str | None) -> bool:
    """Whether process `pid` is `ancestor` or runs under it, where `ancestor` is still the
    process that started at `started` ticks."""
    # RULE: a dead or reused ancestor pid proves nothing
    if started is None or start_ticks(ancestor) != started:
        return False
    return ancestor in dict(_above(pid))


def program(pid: int) -> Path | None:
    """The program file a process runs, as the kernel names it, or None when it is gone. Its
    short name can be set to anything; this cannot. A file replaced since it started still
    names where it was."""
    try:
        return Path(os.readlink(f"/proc/{pid}/exe").removesuffix(" (deleted)"))
    except OSError:
        return None


FileId = tuple[Path, int, int]  # a file's path, inode and size


def program_id(pid: int) -> FileId | None:
    """The program file a process runs, with the inode and size of the very file it started
    from, even one replaced or removed since; None when it is gone."""
    ran = program(pid)
    try:
        held = os.stat(f"/proc/{pid}/exe")
    except OSError:
        return None
    return (ran, held.st_ino, held.st_size) if ran else None


def file_id(path: Path) -> FileId | None:
    """A file's resolved path, inode and size, or None when it is not there."""
    try:
        real = path.resolve()
        held = real.stat()
    except OSError:
        return None
    return (real, held.st_ino, held.st_size)


def _step(pid: int) -> tuple[str, int] | None:
    """A process's start ticks and its parent, or None when it is gone or is init."""
    fields = _stat(pid)
    if fields is None or pid <= 1:
        return None
    return fields[19], int(fields[1])


def _above(pid: int) -> Iterator[tuple[int, str]]:
    """`pid` and each process above it, up to but not including init, with its start ticks."""
    for _ in range(MAX_DEPTH):
        step = _step(pid)
        if step is None:
            return
        yield pid, step[0]
        pid = step[1]


def nearest(pid: int, wanted: Callable[[int], bool]) -> tuple[int, str, bool] | None:
    """The nearest process at or above `pid` that is `wanted`: its pid, its start ticks, and
    whether another wanted process runs above it. None when there is none."""
    hits = filter(lambda hit: wanted(hit[0]), _above(pid))
    found = next(hits, None)
    if found is None:
        return None
    return (*found, next(hits, None) is not None)


def peer_pid(sock: Any) -> int | None:
    """The pid of the process on the other end of a Unix socket, as the kernel names it,
    or None where the system cannot say."""
    option = getattr(socket, "SO_PEERCRED", None)
    # RULE: without the kernels word on the sender no report is taken
    if option is None or sock is None:
        return None
    return _sender(sock, option)


def _sender(sock: Any, option: int) -> int | None:
    """The sender's pid from the kernel's peer credentials; 0 there means none."""
    pid, _uid, _gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, option, struct.calcsize("3i")))
    return pid or None
