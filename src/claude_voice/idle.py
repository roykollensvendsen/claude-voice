"""Builders left idle while work waits: noticed once a minute, said once per episode.

The owner's rule is that a builder never sits idle while its programme's work list has items.
Each programme names its builders and its list in its org file (docs/org-chart.md, "Idle
builders"). When every builder has been idle for the programme's wait and an item is neither
taken, done nor blocked, that is one episode: the manager is told at once, and the voice too
when the programme says so, held at night until the morning. The episode ends when a builder
works again or nothing waits; only then can the next one be flagged.

Only the programme's name and the two counts ever leave here, never an item's text.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import backlog

if TYPE_CHECKING:  # the chart is handed in; importing it here would put this above it
    from .org import Chart, Place, Programme, Role

EVERY = 60.0  # seconds between two looks
NIGHT = (23, 7)  # from this hour until that one, the voice's item waits for the morning


@dataclass(frozen=True)
class Flag:
    programme: Programme
    counts: backlog.Counts

    @property
    def key(self) -> str:
        return self.programme.code

    def to_manager(self) -> str:
        p = self.programme
        return f"All builders in {p.name} idle {p.idle_after_min} min; {self.counts.said()}."

    def to_voice(self) -> str:
        p = self.programme
        return f"{p.name}: all builders idle {p.idle_after_min} minutes with {self.counts.said()}."


@dataclass(frozen=True)
class RoleFlag:
    programme: Programme
    role: Role
    free: int

    @property
    def key(self) -> str:
        return f"{self.programme.code}/{self.role.code}"

    def to_manager(self) -> str:
        items = f"{self.free} free item{'' if self.free == 1 else 's'} waiting"
        return f"{self.role.name} idle {self.programme.idle_after_min} min, holding nothing; {items}."


def _sessions(
    p: Programme, role: Role, rows: list[dict[str, Any]], place: Callable[[dict[str, Any]], Place]
) -> list[dict[str, Any]]:
    return [d for d in rows if (at := place(d)).programme is p and at.role is role]


def _repos(p: Programme) -> set[str]:
    return {remote for c in p.components for remote in c.remotes}


def _on(held: str, written: str | None, p: Programme) -> bool:
    """Whether a claim on repository `held` is on the one an item names, or on any of the
    programme's when it names none."""
    if written is None:
        # RULE: a bare issue number counts as claimed in any repository of the programme
        return held in _repos(p) or not _repos(p)
    return held == written or held.endswith("/" + written)


def _free(p: Programme, text: str, live: list[dict[str, Any]]) -> int:
    """How many free items in `text` name no issue, or one nobody holds a live claim on."""

    def claimed(written: str | None, number: int) -> bool:
        return any(c.get("issue") == number and _on(str(c.get("repo")), written, p) for c in live)

    # RULE: an item whose issue another role has claimed is not free
    return sum(1 for written, number in backlog.free(text) if number is None or not claimed(written, number))


def _unknown_holder(p: Programme, live: list[dict[str, Any]]) -> bool:
    """Whether a claim on the programme's repositories is held by a name that is none of its
    role codes, so who holds what cannot be told."""
    codes = {r.code for r in p.roles}
    return any(str(c.get("holder")) not in codes and _on(str(c.get("repo")), None, p) for c in live)


def _local_hour(ts: float) -> int:
    return time.localtime(ts).tm_hour


def _idle_long(row: dict[str, Any], since: float) -> bool:
    """Whether Claude Code has shown the session as idle since before `since`."""
    # RULE: a builder waiting on a prompt is not idle
    if row.get("status") != "idle":
        return False
    changed = row.get("statusUpdatedAt")
    if not isinstance(changed, int | float) or isinstance(changed, bool):
        return False  # no time to go by, so not known to be idle that long
    return changed / 1000 <= since


class Episodes:
    """What a once-a-minute look over the programmes remembers while the bridge runs: the
    episodes already flagged, and the voice's items held for the morning."""

    def __init__(
        self, state: Path, clock: Callable[[], float] = time.time, hour: Callable[[float], int] = _local_hour
    ) -> None:
        self.state = state
        self.clock = clock
        self.hour = hour
        self.last: float | None = None
        self.flagged: set[str] = set()
        self.held: dict[str, Any] = {}

    def _due(self, now: float) -> bool:
        """Whether a minute has passed since the last look; if so, this one counts as the last."""
        if self.last is not None and now - self.last < EVERY:
            return False
        self.last = now
        return True

    def _night(self, now: float) -> bool:
        start, end = NIGHT
        hour = self.hour(now)
        return hour >= start or hour < end

    def _counts(self, p: Programme) -> backlog.Counts | None:
        """The programme's work list counts; None when it names no list, or one outside the
        state folder. Raises OSError when the list cannot be read just now."""
        if not p.backlog:
            return None
        try:
            return backlog.read(self.state, p.backlog)
        except backlog.Outside:
            return None  # org check says why

    def _all_idle(self, p: Programme, rows: list[dict[str, Any]], place: Callable[[dict[str, Any]], Place]) -> bool:
        builders = p.builders()
        if not builders:
            return False
        since = self.clock() - p.idle_after_min * 60
        # RULE: a builder role with no running session counts as idle
        return all(all(_idle_long(d, since) for d in _sessions(p, role, rows, place)) for role in builders)


class RoleWatch(Episodes):
    """One builder role idle with nothing held while a free item waits, while others work:
    its programme's manager hears once per episode (docs/org-chart.md, "One idle builder")."""

    def again(self, key: str) -> None:
        """Flag role `key`'s episode once more at the next look: its message never left."""
        self.flagged.discard(key)

    def look(
        self,
        chart: Chart,
        rows: list[dict[str, Any]],
        place: Callable[[dict[str, Any]], Place],
        live: list[dict[str, Any]] | None,
    ) -> list[RoleFlag]:
        """What to tell the managers now; `live` is the live claims, None when they cannot be read."""
        if not self._due(self.clock()):
            return []
        if live is None:
            # RULE: claims that cannot be read for a moment keep the episode
            return []
        flags: list[RoleFlag] = []
        for p in chart.programmes:
            try:
                found = self._idle_roles(p, rows, place, live)
            except OSError:
                continue  # a work list being written keeps the episode as it stands
            flags += self._new(p, found)
        return flags

    def _new(self, p: Programme, found: list[RoleFlag]) -> list[RoleFlag]:
        """The flags not yet said in this episode; a role not found any more ends its episode."""
        now = {f.key: f for f in found}
        # RULE: a builder that works ends the episode and a later idle starts a new one
        self.flagged -= {key for key in self.flagged if key.startswith(f"{p.code}/") and key not in now}
        # RULE: one builder idle holding nothing with a free item tells its manager once
        fresh = [f for key, f in now.items() if key not in self.flagged]
        self.flagged |= now.keys()
        return fresh

    def _left_alone(
        self,
        p: Programme,
        rows: list[dict[str, Any]],
        place: Callable[[dict[str, Any]], Place],
        live: list[dict[str, Any]],
    ) -> bool:
        """Whether `p` gets no line about one builder: it names no work list, every builder is
        idle, or a claim is held by a name none of its roles has."""
        # RULE: every builder idle leaves it to the whole programme flag
        if not p.backlog or self._all_idle(p, rows, place):
            return True
        # RULE: a claim held by a name the org file does not know tells no one
        return _unknown_holder(p, live)

    def _idle_roles(
        self,
        p: Programme,
        rows: list[dict[str, Any]],
        place: Callable[[dict[str, Any]], Place],
        live: list[dict[str, Any]],
    ) -> list[RoleFlag]:
        """Each builder role of `p` idle long, holding nothing, while a free item waits."""
        if self._left_alone(p, rows, place, live):
            return []
        try:
            text = backlog.text(self.state, p.backlog)
        except backlog.Outside:
            return []  # org check says why
        free = _free(p, text, live)
        # RULE: a builder holding a claim is not told
        held = backlog.taken(text) | {str(c.get("holder")) for c in live}
        since = self.clock() - p.idle_after_min * 60

        def idle_long(role: Role) -> bool:
            sessions = _sessions(p, role, rows, place)
            return bool(sessions) and all(_idle_long(d, since) for d in sessions)

        return [RoleFlag(p, r, free) for r in p.builders() if free and r.code not in held and idle_long(r)]


class Watch(Episodes):
    """Idle builders: the episodes flagged while the bridge runs, and the voice's held items."""

    def again(self, key: str) -> None:
        """Flag programme `key`'s episode once more at the next look: its message never left."""
        self.flagged.discard(key)

    def _waiting(self, p: Programme) -> backlog.Counts | None:
        """The work list's counts when an item waits for a builder; None otherwise. Raises
        OSError when the list cannot be read just now."""
        counts = self._counts(p)
        return counts if counts and counts.waiting else None

    def look(
        self, chart: Chart, rows: list[dict[str, Any]], place: Callable[[dict[str, Any]], Place]
    ) -> tuple[list[Flag], list[Flag]]:
        """What to tell the managers now, and what to tell the voice now."""
        now = self.clock()
        if not self._due(now):
            return [], []
        managers: list[Flag] = []
        voice: list[Flag] = []
        for p in chart.programmes:
            try:
                counts = self._waiting(p) if self._all_idle(p, rows, place) else None
            except OSError:
                # RULE: a work list that cannot be read for a moment keeps the episode
                continue  # the episode stays as it stands
            if counts is None:
                # RULE: an episode ends when a builder works or nothing waits
                self.flagged.discard(p.code)
                self.held.pop(p.code, None)
                continue
            # RULE: all builders idle with an item waiting is flagged once per episode
            if p.code in self.flagged:
                continue
            self.flagged.add(p.code)
            flag = Flag(p, counts)
            managers.append(flag)
            if p.idle_report:
                self.held[p.code] = flag
        # RULE: the voice hears of idle builders at night only in the morning
        if not self._night(now):
            voice, self.held = list(self.held.values()), {}
        return managers, voice
