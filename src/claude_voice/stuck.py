"""A session that can't ask, stuck: noticed within two minutes, said once per spell (#414).

A session the bridge launched from a role set to never ask (permission_mode "dontAsk") cannot
put a box in front of the owner. When it is stuck anyway, the owner hears it, and so do the
running sessions of its programme, so none of them sits waiting on it. Three conditions, each
on its own:

1. asks: its status is "waiting" past `wait_s`. For such a session that can only be a question;
2. refused: the same call (session and call hash) is refused `refusals` times within
   `refusal_window_min`. Only refusals matched to the hook's record are counted, by the caller;
3. quiet: busy, with its transcript unchanged for `quiet_min`. A last entry that is a tool call
   with no result yet is never "no movement": a mutation or ratchet run may sit far longer.

A spell ends on the session's next transcript growth or its next change of status, and each
spell is said once. All of this lives in memory, so a bridge restart starts afresh. Nothing
here sets a time limit on anything, stops anything, or types into any session.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ASKS, REFUSED, QUIET = "asks", "refused", "quiet"
#: How much of a transcript's end is read to find its last turn.
TAIL_BYTES = 256 * 1024
#: The line each running peer of a stuck session gets. Fixed here; only the role's name goes in.
PEER_LINE = "{role} is stuck; don't wait on it."


@dataclass(frozen=True)
class Limits:
    wait_s: float = 90
    refusals: int = 3
    refusal_window_min: float = 10
    quiet_min: float = 10


@dataclass(frozen=True)
class Seen:
    """One look at a watched session."""

    session: str
    role: str  # the role's name from the owner's roles table, never the session's own title
    programme: str  # the programme's code, or "" for none
    status: str
    size: int  # how long its transcript is
    open_tool: bool  # whether its last entry is a tool call with no result yet


@dataclass(frozen=True)
class Peer:
    """A running session, where the org chart places it, and the name it answers to."""

    session: str
    programme: str
    address: str


@dataclass(frozen=True)
class Spell:
    seen: Seen
    condition: str

    @property
    def needs_away(self) -> bool:
        """Whether the voice hears it only while nobody is at the laptop."""
        # RULE: a quiet session reaches the voice only while the owner is away
        return self.condition == QUIET

    def to_voice(self, limits: Limits) -> str:
        role = self.seen.role
        if self.condition == ASKS:
            return f"{role} can't ask, but asks a question, and is stuck."
        if self.condition == REFUSED:
            return (
                f"{role} is stuck: the same call was refused {limits.refusals} times "
                f"in {limits.refusal_window_min:g} minutes."
            )
        return f"{role} is stuck: busy {limits.quiet_min:g} minutes with nothing new in its conversation."

    def peer_line(self) -> str:
        return PEER_LINE.format(role=self.seen.role)


def call_key(tool: str, given: Any) -> str:
    """The same refused call gives the same key. It is kept in memory only, never said or
    stored, and needs none of the hook's hash, which may change."""
    return json.dumps([tool, given], sort_keys=True, default=str)


def _turns(path: Path) -> list[dict[str, Any]]:
    """The user and assistant entries at the end of a transcript, oldest first."""
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - TAIL_BYTES))
        lines = f.read().splitlines()
    out = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("type") in ("user", "assistant"):
            out.append(entry)
    return out


def _tool_uses(entry: dict[str, Any]) -> list[Any]:
    content = (entry.get("message") or {}).get("content")
    if not isinstance(content, list):
        return []
    return [c for c in content if isinstance(c, dict) and c.get("type") == "tool_use"]


def transcript_state(path: Path) -> tuple[int, bool]:
    """How long the transcript is, and whether its last turn is a tool call with no result yet.
    A missing or unreadable transcript is empty, with nothing open."""
    try:
        size = path.stat().st_size
        turns = _turns(path)
    except OSError:
        return 0, False
    return size, bool(turns) and bool(_tool_uses(turns[-1]))


def peers(spell: Spell, running: list[Peer]) -> list[str]:
    """Who gets the peer line: each running session in the stuck one's programme, once, but
    never the stuck session itself. A session in no programme has no peers."""
    stuck_one, programme = spell.seen.session, spell.seen.programme
    if not programme:
        return []
    out: list[str] = []
    told: set[str] = set()
    for p in running:
        # RULE: the peer line goes only to the other running sessions of the same programme
        if p.programme != programme or p.session == stuck_one or p.session in told:
            continue
        told.add(p.session)
        out.append(p.address)
    return out


class Watch:
    """What each watched session last showed, and since when, while the bridge runs."""

    def __init__(self, limits: Limits, clock: Callable[[], float] = time.time) -> None:
        self.limits = limits
        self.clock = clock
        self.status: dict[str, tuple[str, float]] = {}
        self.size: dict[str, tuple[int, float]] = {}
        self.refusals: dict[tuple[str, str], list[float]] = {}
        self.in_spell: set[str] = set()

    def refusal_seen(self, session: str, call: str) -> None:
        """Count one refusal of `call` by `session`, already matched to the hook's record."""
        self.refusals.setdefault((session, call), []).append(self.clock())

    def _moved(self, s: Seen, now: float) -> bool:
        """Note what `s` shows; whether its status changed or its transcript grew since the last look."""
        status, size = self.status.get(s.session), self.size.get(s.session)
        changed = status is not None and status[0] != s.status
        grew = size is not None and s.size != size[0]
        if status is None or changed:
            self.status[s.session] = (s.status, now)
        if size is None or grew:
            self.size[s.session] = (s.size, now)
        return changed or grew

    def _repeated(self, session: str, now: float) -> bool:
        """Whether one call of `session` was refused often enough within the window."""
        since = now - self.limits.refusal_window_min * 60
        hit = False
        for key, times in list(self.refusals.items()):
            times[:] = [t for t in times if t >= since]
            # RULE: a refused call with no refusal left in the window is dropped
            if not times:
                del self.refusals[key]
                continue
            # RULE: the same call refused three times in ten minutes is stuck
            if key[0] == session and len(times) >= self.limits.refusals:
                hit = True
                del self.refusals[key]
        return hit

    def _condition(self, s: Seen, now: float) -> str | None:
        # The wait counts from the bridge's own first look, never from statusUpdatedAt: that
        # comes from a file the session itself can write. Right after a restart a session that
        # already waits is told late, but within wait_s plus one poll: inside the two minutes.
        # RULE: a session waiting past the limit asks a question
        if s.status == "waiting" and now - self.status[s.session][1] > self.limits.wait_s:
            return ASKS
        if self._repeated(s.session, now):
            return REFUSED
        # RULE: an open tool call is never no movement
        if s.status == "busy" and not s.open_tool and now - self.size[s.session][1] >= self.limits.quiet_min * 60:
            return QUIET
        return None

    def _forget(self, present: set[str]) -> None:
        for kept in (self.status, self.size):
            for gone in set(kept) - present:
                del kept[gone]
        # RULE: refusals of a session the watch does not see are forgotten
        self.refusals = {key: times for key, times in self.refusals.items() if key[0] in present}
        self.in_spell &= present

    def look(self, seen: list[Seen]) -> list[Spell]:
        """The spells that start now, each once."""
        now = self.clock()
        self._forget({s.session for s in seen})
        out: list[Spell] = []
        for s in seen:
            # RULE: a spell is said once until the session moves
            if self._moved(s, now):
                self.in_spell.discard(s.session)
            if s.session in self.in_spell:
                continue
            if condition := self._condition(s, now):
                self.in_spell.add(s.session)
                out.append(Spell(s, condition))
        return out
