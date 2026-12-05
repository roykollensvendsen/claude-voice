"""The cap on running workers (#403): how many Claude Code sessions may run on the machine
before the bridge refuses to start another builder. Memory belongs to the machine, so the cap
is `[sessions] max_workers` in the bridge settings.

The count comes from the kernel: each process whose program file is a known copy of Claude
Code, and whose parent is not one too. It never trusts the files sessions write about
themselves, which a session can write, so false ones could block every start. The names in a
refusal come from those files, since they only help the reader. The coordinating roles the
bridge launched are left out of the count, by the process each one's record holds.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterable
from typing import Any

import psutil


def _parent(pid: int) -> int | None:
    with contextlib.suppress(psutil.Error, OSError):
        return psutil.Process(pid).ppid()
    return None


def running(
    is_claude: Callable[[int], bool],
    pids: Iterable[int] | None = None,
    parent: Callable[[int], int | None] = _parent,
) -> list[int]:
    """The Claude Code sessions the kernel shows: each Claude Code process whose parent isn't one."""
    found = {pid for pid in (psutil.pids() if pids is None else pids) if is_claude(pid)}
    # RULE: the worker cap counts a Claude Code session once, not the Claude Code processes under it
    return sorted(pid for pid in found if parent(pid) not in found)


def names(rows: Iterable[dict[str, Any]]) -> dict[int, str]:
    """The name each running session's own file gives its process, for a refusal to show."""
    return {int(d["pid"]): str(d.get("name") or d.get("sessionId")) for d in rows if d.get("pid")}


def refusal(cap: int | None, counted: list[int], names: dict[int, str]) -> str | None:
    """Why a builder may not start now, or None when it may."""
    # RULE: at the worker cap a builder start is refused, naming the sessions that run
    if cap is None or len(counted) < cap:
        return None
    named = ", ".join(names.get(pid, f"process {pid}") for pid in counted)
    return f"{len(counted)} Claude Code sessions run, and the cap is {cap}. Stop one first: {named}"
