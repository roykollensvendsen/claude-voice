"""What a role needs before it may start, checked in one place for every way a role starts.

The bridge's `start_role` uses it today. A command that brings an ended role back will use it
too (#602), so both pass the same checks and start with the same folder and settings.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config, doctor, roles

#: The approver role, retired (approver v4.1): a roles file may still name it, but it never starts.
RETIRED_ROLE = "approver"


class Refused(Exception):
    """The role may not start; the text says why and what to do."""


@dataclass(frozen=True)
class Start:
    """What one role starts with, once every check has passed."""

    spec: dict[str, Any]
    folder: Path
    name: str
    settings: str
    model: str | None = None  # the full model id from the bridge settings; None when none is chosen
    mode: str | None = None  # the permission mode from the owner's roles file; None to start as before

    @property
    def fingerprint(self) -> str:
        """sha256 of the exact settings text Claude Code is handed. The role's record keeps it,
        so a later wake can tell whether the role's definition changed since it started."""
        return hashlib.sha256(self.settings.encode("utf-8")).hexdigest()


#: What a start says when the settings switch the roles off (ADR-CV-029).
ROLES_OFF = "No role starts: the settings switch roles off with [features] off. Nothing was started."


def table(repos: config.Config, roles_file: Path | None) -> dict[str, dict[str, Any]]:
    """Every role: the built-in ones, with the settings file's clone and upstream, then the owner's roles file.
    Empty when the settings switch roles off, so every path that starts a role finds none."""
    # RULE: with roles off the role table is empty
    if "roles" in repos.features_off:
        return {}
    contribute = repos.paths.contribute
    built_in = {"folder": str(contribute) if contribute else "", "upstream": repos.repos.claude_voice}
    return roles.load(roles_file, built_in)


def _never_starts(role: str, table: dict[str, dict[str, Any]]) -> None:
    """Refuse a role that may never start here, whatever its spec says."""
    # RULE: the retired approver role never starts
    if role == RETIRED_ROLE:
        raise Refused("The approver is retired, so it does not start; remove it from the roles file.")
    # RULE: with roles off no role starts by any path
    if not table:
        raise Refused(ROLES_OFF)


def checked(role: str, table: dict[str, dict[str, Any]], host: doctor.Host, model: str | None = None) -> Start:
    """The role's folder, name, settings and model, or a refusal. An unknown role is a
    LookupError that names the roles there are. `model` is the bridge settings' one choice."""
    _never_starts(role, table)
    if role not in table:
        raise LookupError(f"No role {role!r}; there are: {', '.join(sorted(table))}")
    spec = table[role]
    blockers = doctor.before_role(host, spec) if spec.get("guard") else []
    # RULE: a contribute session does not start while something it needs is missing
    if blockers:
        raise Refused(
            "Not started; first: " + "; ".join(f"{b['title']}: {b['detail']}. Fix: {b['fix']}" for b in blockers)
        )
    folder = roles.folder_for(spec)
    settings = roles.settings_for(spec, role)  # a role whose settings file is refused does not start
    name = str(spec.get("name") or role)
    return Start(spec=spec, folder=folder, name=name, settings=settings, model=model, mode=_mode(spec))


def _mode(spec: dict[str, Any]) -> str | None:
    """The role's permission mode, or a refusal when the roles file names one that does not exist."""
    try:
        # RULE: the checked start carries the permission mode
        return roles.permission_mode(spec)
    except LookupError as exc:
        raise Refused(str(exc)) from None


#: The one route a start comes by today. The bridge cannot tell which session made an MCP call,
#: so the manager hears that plainly; the local door will name the role bound to its caller.
MCP_ROUTE = "over MCP, caller unknown"


def told_line(role: str, name: str, issue: str | None, route: str = MCP_ROUTE) -> str:
    """The line a role's manager hears when the role starts (#403)."""
    what = f" for {issue}" if issue else ""
    return f"{name} started as role {role}{what}, {route}."
