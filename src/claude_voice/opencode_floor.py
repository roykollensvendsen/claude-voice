"""The floor every OpenCode session the bridge starts runs under (harness layer v1.2, k1).

Every session runs as the owner, so these rules guard against slips, not intent. Shell
commands and edits ask first, folders outside the session's own are refused, and the owner's
private folders are refused by name, for the session whose own folder holds them.

The bridge writes the floor into its own state folder, one owner-only file per session,
which sessions are denied. It is never a project's own `opencode.json`, which the session
could change.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import safefile

SCHEMA = "https://opencode.ai/config.json"

#: Folders under the home that run as the owner or hold the owner's logins.
PRIVATE = (
    ".claude",
    ".config/gh",
    ".ssh",
    ".opencode",
    ".config/opencode",
    ".local/share/opencode",
    ".local/state/opencode",
    ".cache/opencode",
    ".config/claude-voice",
    ".local/state/claude-voice",
    ".local/share/claude-voice",
    ".gnupg",
)
#: The main rules, whose secret files and owner-run paths the floor refuses too.
RULES = Path(__file__).with_name("permissions.json")


def _from_rules(home: Path) -> list[str]:
    """The main rules' secret files and owner-run home paths, as OpenCode patterns. In those,
    `*` crosses folders, so a secret file's leading `*` stands anywhere, as in the main rules."""
    raw = json.loads(RULES.read_text(encoding="utf-8"))
    secrets = list(raw["secrets"]["files"])
    owner_run = [f"{home.as_posix()}/{path}" for path in raw["what later runs as the owner"]["home"]]
    return secrets + owner_run


#: OpenCode's session ids, and nothing that could name another file.
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def floor(home: Path) -> dict[str, Any]:
    """The permission config: ask before shell and edits, refuse other folders and the
    owner's private ones. OpenCode takes the last rule that matches, so each refusal comes
    after the catch-all."""
    refused: dict[str, str] = {}
    for folder in PRIVATE:
        place = f"{home.as_posix()}/{folder}"
        # RULE: every folder that runs as the owner is refused to reads and edits
        refused |= {place: "deny", f"{place}/**": "deny"}
    # RULE: every secret and owner-run path of the main rules is refused
    refused |= dict.fromkeys(_from_rules(home), "deny")
    return {
        "$schema": SCHEMA,
        "permission": {
            "bash": "ask",
            "edit": {"*": "ask", **refused},
            "read": {"*": "allow", **refused},
            "external_directory": "deny",
        },
    }


def write(state: Path, session: str, home: Path) -> Path:
    """Write `session`'s floor into the bridge's state folder, whole or not at all."""
    # RULE: a session id that could name another file is refused
    if not SESSION_ID.fullmatch(session):
        raise ValueError(f"not an OpenCode session id: {session!r}")
    folder = state / "opencode"
    safefile.private_folder(folder)
    path = folder / f"{session}.json"
    safefile.replace(path, json.dumps(floor(home), indent=2) + "\n")
    return path
