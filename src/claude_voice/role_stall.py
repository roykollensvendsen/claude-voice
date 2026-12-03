"""A builder role with no movement on a taken item: one line to its manager (#433, role stall v1).

A taken line in a programme's work list names a role by its code, "b6: taken 10:15". When
none of that role's running sessions has moved for `after_min` minutes while the item stays
taken and not done, the programme's manager hears it once: the role's name, never the item.

Movement is #414's (stuck.py): the transcript grows or the status changes. A session whose
last entry is a tool call with no result yet is never "no movement". A role with no running
session is left to the idle watch. The episode ends when the role moves, or the item is done
or no longer taken. Nothing here types into a session, restarts, stops or limits anything.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

AFTER_MIN = 30


@dataclass(frozen=True)
class Session:
    sid: str
    status: str
    size: int
    open_tool: bool


@dataclass(frozen=True)
class Taken:
    """A role named by a taken item, with its running sessions as the org chart places them."""

    programme: str
    code: str
    name: str  # from the org file
    sessions: tuple[Session, ...]


@dataclass(frozen=True)
class Flag:
    programme: str
    name: str
    after_min: int

    def to_manager(self) -> str:
        return f"{self.name} has shown no movement for {self.after_min} min on a taken item."


class Watch:
    """When each session last moved, and which roles were told, while the bridge runs."""

    def __init__(self, after_min: int = AFTER_MIN, clock: Callable[[], float] = time.time) -> None:
        self.after_min, self.clock = after_min, clock
        self.seen: dict[str, tuple[str, int, float]] = {}  # session: status, size, since
        self.told: set[tuple[str, str]] = set()

    def _since(self, s: Session, now: float) -> float:
        """When `s` last moved; the first look counts as a move."""
        last = self.seen.get(s.sid)
        if last is None or (last[0], last[1]) != (s.status, s.size):
            self.seen[s.sid] = (s.status, s.size, now)
            return now
        return last[2]

    def _still(self, role: Taken, now: float) -> bool:
        """Whether the role has shown no movement for long enough."""
        moved = max(self._since(s, now) for s in role.sessions)
        # RULE: a role with an open tool call is never told
        if any(s.open_tool for s in role.sessions):
            return False
        return now - moved >= self.after_min * 60

    def look(self, taken: list[Taken]) -> list[Flag]:
        """The roles to tell their manager about now, each once per episode."""
        now = self.clock()
        here = {(r.programme, r.code) for r in taken}
        self.told &= here  # an item done or no longer taken ends its episode
        live = {s.sid for r in taken for s in r.sessions}
        self.seen = {k: v for k, v in self.seen.items() if k in live}
        out = []
        for role in taken:
            key = (role.programme, role.code)
            if not role.sessions:
                continue  # left to the idle watch
            if not self._still(role, now):
                self.told.discard(key)
                continue
            # RULE: a role with no movement on a taken item tells its manager once
            if key not in self.told:
                self.told.add(key)
                out.append(Flag(role.programme, role.name, self.after_min))
        return out
