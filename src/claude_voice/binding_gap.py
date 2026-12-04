"""Builders that run with no record from the bridge (#403, "the binding gap").

A builder started by hand has no role record, so the bridge cannot resume it, tie claims to it,
or watch it for stalls. Its programme's manager hears of it once per name, so it can start the
builder through start_role instead. The bridge only names it: matching a name never binds,
resumes or claims anything.
"""

from __future__ import annotations

from collections.abc import Iterable


def line(name: str) -> str:
    """What the manager hears about one builder with no record."""
    return (
        f"{name} runs as a builder with no record from the bridge, so it can't be resumed or watched."
        " Start it with start_role to close that gap."
    )


class Gap:
    """Which unbound builders the managers have heard of, so each name is said once."""

    def __init__(self) -> None:
        self.told: set[str] = set()

    def new(self, unbound: Iterable[str]) -> list[str]:
        """The names to tell of now. A name still unbound is never told again; one that leaves
        and comes back is told again."""
        now = list(dict.fromkeys(unbound))
        # RULE: a builder with no record from the bridge is told to its manager once per name
        fresh = [name for name in now if name not in self.told]
        self.told = set(now)
        return fresh
