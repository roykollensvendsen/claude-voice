"""A programme's manager gone quiet while work is taken or waits: told to the voice once per episode.

On 21.11 a feature stood still for hours while the manager's own session sat idle, and nothing
noticed (#433). Here, a running manager whose sessions have all been idle for SILENT_MIN, in a
programme whose work list has items taken or waiting, is one episode. The voice hears one
sentence, held at night until the morning like idle builders. The episode ends when a manager
works again or nothing is taken or waits.

A manager that is busy, such as in a long tool run, or waiting on a prompt, is never silent.
Nothing is restarted, killed or sent to any session. Only the programme's name and the counts
leave here, never an item's text.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import backlog, idle

if TYPE_CHECKING:  # the chart is handed in; importing it here would put this above it
    from .org import Chart, Place, Programme

SILENT_MIN = 30


@dataclass(frozen=True)
class Flag:
    programme: Programme
    counts: backlog.Counts

    def to_voice(self) -> str:
        c = self.counts
        return (
            f"{self.programme.name}: the manager has been silent {SILENT_MIN} minutes while "
            f"{c.taken} item{'' if c.taken == 1 else 's'} {'is' if c.taken == 1 else 'are'} taken "
            f"and {c.waiting} wait."
        )


class Watch:
    """Remembers the episodes told while the bridge runs, and the voice's held items."""

    def __init__(
        self, state: Path, clock: Callable[[], float] = time.time, hour: Callable[[float], int] = idle._local_hour
    ) -> None:
        self.state = state
        self.clock = clock
        self.hour = hour
        self.last: float | None = None
        self.flagged: set[str] = set()
        self.held: dict[str, Flag] = {}

    def _silent(self, p: Programme, rows: list[dict[str, Any]], place: Callable[[dict[str, Any]], Place]) -> bool:
        since = self.clock() - SILENT_MIN * 60

        def leads(d: dict[str, Any]) -> bool:
            at = place(d)
            return at.programme is p and at.role is not None and at.role.code == "manager"

        managers = [d for d in rows if leads(d)]
        # RULE: a manager is silent only when all its sessions are idle that long
        return bool(managers) and all(idle._idle_long(d, since) for d in managers)

    def _busy(self, p: Programme) -> backlog.Counts | None:
        """The work list's counts when an item is taken or waits; None otherwise. Raises
        OSError when the list cannot be read just now."""
        if not p.backlog:
            return None
        try:
            counts = backlog.read(self.state, p.backlog)
        except backlog.Outside:
            return None  # org check says why
        return counts if counts.taken or counts.waiting else None

    def look(self, chart: Chart, rows: list[dict[str, Any]], place: Callable[[dict[str, Any]], Place]) -> list[Flag]:
        """What to tell the voice now."""
        now = self.clock()
        if self.last is not None and now - self.last < idle.EVERY:
            return []
        self.last = now
        for p in chart.programmes:
            try:
                counts = self._busy(p) if self._silent(p, rows, place) else None
            except OSError:
                continue  # the episode stays as it stands
            if counts is None:
                self.flagged.discard(p.code)
                self.held.pop(p.code, None)
                continue
            # RULE: a silent manager with work taken or waiting is told once per episode
            if p.code in self.flagged:
                continue
            self.flagged.add(p.code)
            self.held[p.code] = Flag(p, counts)
        start, end = idle.NIGHT
        hour = self.hour(now)
        # RULE: the voice hears of a silent manager at night only in the morning
        if hour >= start or hour < end:
            return []
        out, self.held = list(self.held.values()), {}
        return out
