"""Bind a role woken by cv up to its new process again (issue claims v1.1, #622).

The claims door knows a role by the process the bridge recorded for it. After `cv up` the role
runs as a new process, so its own claim calls were refused. On each look, the bridge alone moves
the record to the new process, and only when every check holds. Each check reads the kernel or
Claude Code's own list, never a file a session can write. `cv up` itself still writes nothing.

A record keeps the boot it was made under: its boot id says which boot, and its boot time turns
start ticks into a wall-clock time, so a role woken after a reboot can be bound again.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import lineage

log = logging.getLogger(__name__)

#: Across boots, how much later than the record a process must start to count as later.
MARGIN_SECONDS = 2.0
#: How long Claude Code's answer about one record is kept: asking starts a program, on the door's thread.
KEPT_SECONDS = 30.0
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


def boot_time() -> float | None:
    """When this boot began, in seconds since the epoch (btime in /proc/stat), or None."""
    try:
        lines = Path("/proc/stat").read_text(encoding="ascii").splitlines()
    except OSError:
        return None
    return next((float(line.split()[1]) for line in lines if line.startswith("btime ")), None)


def boot_id() -> str | None:
    """The kernel's id for this boot, or None where it has none."""
    try:
        return BOOT_ID.read_text(encoding="ascii").strip() or None
    except OSError:
        return None


def _hz() -> float:
    sysconf = getattr(os, "sysconf", None)  # Windows has none, and its type stubs say so
    if sysconf is None:
        return 100.0
    try:
        return float(sysconf("SC_CLK_TCK"))
    except (ValueError, OSError):
        return 100.0


@dataclass(frozen=True)
class Seen:
    """A process as the kernel shows it: its arguments, its folder resolved, its start ticks."""

    pid: int
    argv: tuple[str, ...]
    cwd: str | None
    ticks: str | None


def _one(pid: int) -> Seen | None:
    """The process `pid` if it resumes a conversation, or None."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        if b"--resume" not in raw:
            return None
        cwd = os.path.realpath(os.readlink(f"/proc/{pid}/cwd"))
    except OSError:
        return None
    argv = tuple(part.decode(errors="replace") for part in raw.split(b"\0") if part)
    return Seen(pid, argv, cwd, lineage.start_ticks(pid))


def processes() -> list[Seen]:
    """Every process that resumes a conversation, read from /proc; none where there is no /proc."""
    try:
        pids = [int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit()]
    except OSError:
        return []
    return [s for s in map(_one, pids) if s is not None]


@dataclass(frozen=True)
class Kernel:
    """What the rebind reads from the kernel. The bridge passes the real one; tests pass fakes."""

    seen: Callable[[], Iterable[Seen]] = processes
    ticks: Callable[[int], str | None] = lineage.start_ticks
    boot: Callable[[], float | None] = boot_time
    boot_id: Callable[[], str | None] = boot_id
    hz: float = field(default_factory=_hz)


def shapes(held: dict[str, Any]) -> list[tuple[str, ...]]:
    """The arguments a woken role's process runs with: the ones `cv up` builds, and no other."""
    return [("--bg", "--resume", str(held.get("id")))]


def dead(held: dict[str, Any], kernel: Kernel) -> bool:
    """Whether the recorded process is gone: another boot, or its pid gone or used again."""
    # RULE: a record from before boot ids is never rebound
    if not held.get("boot_id"):
        return False
    if held.get("boot_id") != kernel.boot_id():
        return True
    # RULE: a live bound process is never rebound
    return kernel.ticks(int(held.get("pid") or 0)) != str(held.get("started"))


def later(held: dict[str, Any], s: Seen, kernel: Kernel) -> bool:
    """Whether `s` started after the recorded process: by ticks on the same boot, and across
    boots by the wall clock, at least MARGIN_SECONDS later."""
    try:
        old, new = int(str(held.get("started"))), int(str(s.ticks))
        if held.get("boot_id") == kernel.boot_id():
            return new > old
        now_boot, old_boot = kernel.boot(), float(held["boot"])
    except (KeyError, TypeError, ValueError):
        return False
    if now_boot is None:
        return False
    return (now_boot + new / kernel.hz) - (old_boot + old / kernel.hz) >= MARGIN_SECONDS


def fits(held: dict[str, Any], s: Seen, kernel: Kernel, is_claude: Callable[[int], bool]) -> bool:
    """Every check the kernel alone can make on `s`."""
    # RULE: only the command cv up builds is rebound
    if s.argv[1:] not in shapes(held):
        return False
    # RULE: a process that is not claude is never rebound
    if not is_claude(s.pid):
        return False
    # RULE: only a process in the role's own folder is rebound
    if s.cwd != held.get("folder"):
        return False
    # RULE: only a process that started after the last binding is rebound
    return later(held, s, kernel)


class Rebinder:
    """The bridge's look for woken roles. `kept(name, conversation, folder)` asks Claude Code
    whether it keeps the conversation as a background session of the role's name;
    `tell(role, line)` reaches the role's manager."""

    def __init__(
        self,
        store: Any,
        roles: Callable[[], dict[str, Any]],
        is_claude: Callable[[int], bool],
        kept: Callable[[str, str, str], bool],
        tell: Callable[[str, str], None],
        kernel: Kernel | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store, self.roles, self.is_claude, self.tell = store, roles, is_claude, tell
        self.kernel, self.clock, self.ask = kernel or Kernel(), clock, kept
        self.warned: set[tuple[str, str]] = set()
        self.answers: dict[tuple[str, str, str], tuple[float, bool]] = {}

    def kept(self, name: str, conversation: str, folder: str) -> bool:
        """Claude Code's answer about one record, asked again only once KEPT_SECONDS have passed."""
        record, now = (name, conversation, folder), self.clock()
        before = self.answers.get(record)
        # RULE: Claude Code is asked about one record at most once in thirty seconds
        if before is not None and now - before[0] < KEPT_SECONDS:
            return before[1]
        said = self.ask(*record)
        self.answers[record] = (now, said)
        return said

    def look(self) -> None:
        """Bind each role whose recorded process is dead to the one process that proves it is
        the role woken again; with two such processes, bind none and tell the manager once."""
        found: list[Seen] | None = None
        for role in self.roles():
            held = self.store.get_setting(f"role:{role}")
            if not isinstance(held, dict) or not dead(held, self.kernel):
                continue
            found = list(self.kernel.seen()) if found is None else found
            self._one(role, held, found)

    def _one(self, role: str, held: dict[str, Any], found: list[Seen]) -> None:
        record = (str(held.get("name")), str(held.get("id")), str(held.get("folder")))
        # RULE: only a process Claude Code keeps as the role is rebound
        hits = [s for s in found if fits(held, s, self.kernel, self.is_claude) and self.kept(*record)]
        # RULE: two matching processes bind nobody and the manager hears once
        if len(hits) > 1:
            key = (role, str(held.get("started")))
            if key not in self.warned:
                self.warned.add(key)
                pids = ", ".join(str(s.pid) for s in hits)
                self.tell(role, f"{role} was woken, but processes {pids} all look like it, so none is bound.")
            return
        if hits:
            self._bind(role, held, hits[0])

    def _bind(self, role: str, held: dict[str, Any], s: Seen) -> None:
        # RULE: a rebind writes only the pid, start ticks, boot and rebound time
        moved = {"pid": s.pid, "started": s.ticks, "boot": self.kernel.boot(), "boot_id": self.kernel.boot_id()}
        # RULE: a rebind writes nothing when the record changed since the look
        bound = self.store.replace_setting(f"role:{role}", held, {**held, **moved, "rebound_at": self.clock()})
        if not bound:
            log.info("%s's record changed while the bridge looked; it is left as written", role)
            return
        log.info("%s was woken again; the claims door now knows it as process %d", role, s.pid)
