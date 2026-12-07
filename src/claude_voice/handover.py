"""The short handover a role's old conversation leaves for its fresh start (#617).

When the manager starts a role fresh instead of waking its old conversation, the old one leaves
up to three lines: what is done, what is next, what it still holds. They live in a private file
under the bridge's state folder, one per role, never in a public issue comment. Only the bridge
writes it, so no session can plant a handover for another role. It is read once, then removed,
so an old handover never reaches a later start.
"""

from __future__ import annotations

import contextlib
import os
import re
import stat
from pathlib import Path

from . import safefile

#: The folder under the bridge's state folder that holds one handover file per role.
FOLDER = "handovers"
MOST_LINES = 3
LONGEST = 200
#: The most bytes a handover file may hold: three lines of the longest UTF-8 text, and their ends.
MOST_BYTES = MOST_LINES * (LONGEST * 4 + 1)
#: A role name as roles.toml gives it.
ROLE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
#: Code points a handover line may not hold: controls, and marks that hide text, split lines or
#: flip its direction. Given as numbers, so the source itself holds none of them.
HIDDEN = ((0x00, 0x1F), (0x7F, 0x9F), (0x200B, 0x200F), (0x2028, 0x202E), (0x2060, 0x2069), (0xFEFF, 0xFEFF))
UNPRINTABLE = re.compile("[" + "".join(f"{re.escape(chr(low))}-{re.escape(chr(high))}" for low, high in HIDDEN) + "]")


class Refused(ValueError):
    """A handover this will not keep; the message says why."""


def path_for(state: Path, role: str) -> Path:
    """Where `role`'s handover is kept under the bridge's state folder."""
    # RULE: a handover is kept only under a plain role name
    if not ROLE.fullmatch(role):
        raise Refused(f"{role!r} is not a role name")
    return state / FOLDER / f"{role}.txt"


def write(state: Path, role: str, lines: list[str]) -> Path:
    """Keep `lines` as `role`'s handover, owner-only, replacing any earlier one whole."""
    path = path_for(state, role)
    why = _unfit(lines)
    if why:
        raise Refused(why)
    safefile.private_folder(path.parent)
    # RULE: a handover is never written through a link
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise Refused(f"{path} is not a plain file, so no handover is written there")
    # Bytes, since safefile turns a str's newlines into the system's; take() splits on b"\n".
    safefile.replace(path, "".join(f"{line}\n" for line in lines).encode("utf-8"))
    return path


def take(state: Path, role: str) -> list[str] | None:
    """`role`'s handover, removed as it is read; None when there is none, or none that fits."""
    path = path_for(state, role)
    try:
        # RULE: a handover that is not a plain file is not read
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        with path.open("rb") as held:
            raw = held.read(MOST_BYTES + 1)
    except OSError:
        return None
    # RULE: a handover is read once
    with contextlib.suppress(OSError):
        os.unlink(path)
    try:
        lines = raw.decode("utf-8").split("\n")
    except UnicodeDecodeError:
        return None
    lines = lines[:-1] if lines and not lines[-1] else lines
    # RULE: a handover read back is held to the limits it was written with
    if len(raw) > MOST_BYTES or _unfit(lines):
        return None
    return lines


def _unfit(lines: list[str]) -> str | None:
    """Why `lines` can't be a handover, or None when they can."""
    # RULE: a handover holds at most three lines
    if not 1 <= len(lines) <= MOST_LINES:
        return f"a handover holds one to three lines, not {len(lines)}"
    for line in lines:
        # RULE: a handover line is short and printable
        if not line.strip() or len(line) > LONGEST or UNPRINTABLE.search(line):
            return f"each handover line holds printable text of at most {LONGEST} characters"
    return None
