"""The groups of the bridge an owner can switch off, and the safeguards no one can (ADR-CV-029).

Each group is written once, in ``features.toml`` beside this file: its tools, its lines in the
voice's default rules, its routes, its sockets and its background watchers. The settings file
names groups to switch off with ``[features] off = [...]``; ``config`` reads that list against
the groups and the safeguards here.

The safeguards are one closed list, kept in code and not in the data file, so editing a file
the bridge reads can never turn one into a group. This module depends on nothing else in the
package.
"""

from __future__ import annotations

import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

TABLE = Path(__file__).with_name("features.toml")

#: The groups that go off with another: a role is placed by the org chart (ADR-CV-029's table).
GOES_WITH: dict[str, frozenset[str]] = {"org": frozenset({"roles"})}


def with_those_it_takes(off: Iterable[str]) -> frozenset[str]:
    """The groups `off` names, and each group that goes off with one of them."""
    named = frozenset(off)
    return named.union(*(GOES_WITH.get(name, frozenset()) for name in named))


#: Each safeguard, and the words a refusal names it by. Never a group (ADR-CV-029).
SAFEGUARDS: dict[str, str] = {
    "sign_in": "signing in: OAuth, the page secret and the lockouts",
    "spoken_yes": "the spoken yes before a risky action (ADR-CV-003)",
    "hub_yes": "the yes the hub signs (ADR-CV-018)",
    "pairing": "pairing a machine, and refusing one whose tool list changed until it is approved again",
    "plugin_approval": "approving a plugin by typing its name, and the check of its manifest",
    "billing": "the refusal to run on per-token billing unless a setting of its own chose it",
    "permission_rules": "the shipped permission rules and guards",
    "session_root": "the session root",
    "call_log": "the call log",
}

#: The tools, rule lines and routes the safeguards rest on; no group may hold one of them.
SAFEGUARD_PARTS: frozenset[str] = frozenset(
    {
        "wait_for_yes",  # the voice ends its turn after a question that asks for a yes
        "/api/v1/signin",
        "/api/v1/signout",
        "/authorize",
        "/token",
        "/register",
        "/.well-known/oauth-authorization-server",
        "/.well-known/oauth-protected-resource",
    }
)


@dataclass(frozen=True)
class Group:
    """One group an owner can switch off, whole."""

    name: str
    about: str
    tools: frozenset[str]
    rules: frozenset[str]
    routes: frozenset[str]
    sockets: frozenset[str]
    watchers: frozenset[str]


def _names(table: dict[str, Any], key: str) -> frozenset[str]:
    return frozenset(str(v) for v in table.get(key, []))


@cache
def _read(path: Path = TABLE) -> dict[str, Any]:
    with path.open("rb") as f:
        return tomllib.load(f)


def groups(path: Path = TABLE) -> dict[str, Group]:
    """Each group by name, as the data file writes it."""
    raw: dict[str, dict[str, Any]] = _read(path).get("groups", {})
    return {
        name: Group(
            name,
            str(table.get("about", "")),
            *(_names(table, key) for key in ("tools", "rules", "routes", "sockets", "watchers")),
        )
        for name, table in raw.items()
    }


def core(path: Path = TABLE) -> frozenset[str]:
    """The tools that belong to no group, so no setting can switch them off."""
    return _names(_read(path).get("core", {}), "tools")


def tools_off(off: frozenset[str], path: Path = TABLE) -> frozenset[str]:
    """Every tool of the groups that are off."""
    known = groups(path)
    return frozenset().union(*(known[name].tools for name in off if name in known))


def rules_off(off: frozenset[str], path: Path = TABLE) -> frozenset[str]:
    """The names of the voice's default rules that belong to the groups that are off."""
    known = groups(path)
    return frozenset().union(*(known[name].rules for name in off if name in known))


def routes_off(off: frozenset[str], path: Path = TABLE) -> dict[str, str]:
    """Each web route of the groups that are off, with the group it belongs to."""
    known = groups(path)
    return {route: name for name in sorted(off) if name in known for route in known[name].routes}
