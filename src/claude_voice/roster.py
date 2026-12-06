"""The sessions file: one row per role, kept so the sessions can be brought back (ADR-CV-019).

The bridge writes it from each look at the running sessions. A row says which organisation
and role a session is, where it works, which conversation it runs and which tmux pane holds
it. A row stays when its session ends, because that is when recovery needs it.

Each row also says how its session left (#627). A session gone while its tmux server still
runs left on purpose: `ended`. One gone with its tmux server, or with the machine, is `lost`.
A row is `checked` only while the bridge itself sees a Claude Code program working in a
folder the org chart knows. The live file and the transcript can both be written by a
session, so neither is taken on its word.
"""

from __future__ import annotations

import json
import os
import stat
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Protocol

import tomli_w

from . import lineage, procs, safefile, tmuxing
from .config import STATE_DIR

FILE = STATE_DIR / "sessions.toml"
SOLO = "solo"  # the organisation of a session in no programme
HEADER = "# Written by the claude-voice bridge: one row per role, for bringing sessions back.\n\n"
RUNNING, ENDED, LOST = "running", "ended", "lost"
TMUX, WINDOW = "tmux", "window"
#: Claude Code's own folder under the home folder; sessions are refused writes to it.
CLAUDE_HOME = ".local/share/claude"
#: Where Claude Code keeps each version it installed, under the home folder.
VERSIONS = Path(CLAUDE_HOME) / "versions"
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


class Unreadable(ValueError):
    """The sessions file is there but cannot be read; the message says what to do."""


@dataclass(frozen=True)
class Row:
    organisation: str
    role: str
    folder: str
    conversation: str
    tmux: str
    last_seen: str
    state: str = ""  # running, ended or lost; empty in a row from before #627
    kind: str = ""  # tmux when the bridge saw its tmux server, else window
    checked: str = ""  # "yes" while the bridge's own look agrees with the row
    why: str = ""  # why it is not checked
    pid: str = ""
    started: str = ""  # the pid's start time, in clock ticks after boot
    server: str = ""  # its tmux server, as "socket,pid"
    boot: str = ""  # the boot id it was seen running in
    first: str = ""  # the conversation its process was first seen running


FIELDS = tuple(f.name for f in fields(Row))
REQUIRED = FIELDS[:6]  # the fields every row has had since the file began


@dataclass(frozen=True)
class Vouched:
    """What the bridge saw of a live session for itself; `why` is empty when it checked it."""

    why: str
    pid: str = ""
    started: str = ""
    server: str = ""


@dataclass(frozen=True)
class Look:
    """What a look knows beyond the live files: the boot id, which tmux servers still run, and
    the bridge's own look at each live session. The defaults check nothing."""

    boot: str = ""
    server_up: Callable[[str], bool] = lambda key: False
    vouch: Callable[[dict[str, Any]], Vouched] = field(default=lambda d: Vouched("it was not looked at"))


def _row(d: dict[str, Any], organisation: str | None, now: str, seen: Vouched, boot: str) -> Row:
    return Row(
        organisation or SOLO,
        str(d["name"]),
        str(d.get("cwd") or ""),
        str(d["sessionId"]),
        str(d.get("tmux") or ""),
        now,
        state=RUNNING,
        kind=TMUX if seen.server else WINDOW,
        checked="" if seen.why else "yes",
        why=seen.why,
        pid=seen.pid,
        started=seen.started,
        server=seen.server,
        boot=boot,
    )


def _is_role(d: dict[str, Any]) -> bool:
    """A session in a terminal, with a name and a conversation; the background ones are helpers."""
    return d.get("kind") == "interactive" and bool(d.get("name")) and bool(d.get("sessionId"))


def seen(
    rows: Iterable[Row],
    live: Iterable[dict[str, Any]],
    organisation: Callable[[dict[str, Any]], str | None],
    now: str,
    look: Look = Look(),  # noqa: B008 - frozen, so one shared default is safe
) -> list[Row]:
    """The rows after a look at the running sessions `live` (Claude Code's records of them),
    each placed in its organisation by `organisation`; None is no programme. A row whose
    session is no longer running is marked ended or lost."""
    # RULE: a role that has gone stays in the sessions file
    kept = {(r.organisation, r.role): r for r in rows}
    running = set()
    for d in filter(_is_role, live):
        row = _row(d, organisation(d), now, look.vouch(d), look.boot)
        slot = (row.organisation, row.role)
        row = replace(row, first=_first(kept.values(), row))
        # RULE: a live file rewritten with another conversation clears checked
        if row.conversation != row.first:
            row = replace(row, checked="", why="its process began with another conversation")
        # RULE: a conversation is listed under one role only
        kept = {key: r for key, r in kept.items() if r.conversation != row.conversation}
        kept[slot] = row
        running.add(slot)
    return _settled(kept, running, look)


def _settled(kept: dict[tuple[str, str], Row], running: set[tuple[str, str]], look: Look) -> list[Row]:
    """The rows in order, each that was running and was not seen now marked ended or lost."""
    for slot, r in kept.items():
        if slot not in running and r.state == RUNNING:
            kept[slot] = replace(r, state=_gone(r, look))
    return [kept[key] for key in sorted(kept)]


def came_back(before: Iterable[Row], after: Iterable[Row]) -> str:
    """One line naming each session that was lost and now runs its same conversation again;
    empty when none did. A row is lost only until it is seen running, so each is told once."""
    back = _back(before, after)
    if not back:
        return ""
    one = len(back) == 1
    return f"{len(back)} session{'' if one else 's'} {'is' if one else 'are'} back after the crash: {', '.join(back)}."


def _back(before: Iterable[Row], after: Iterable[Row]) -> list[str]:
    """The roles that were lost and now run their same conversation, in their own organisation."""
    lost = {(r.organisation, r.role): r.conversation for r in before if r.state == LOST}
    # RULE: a lost role running another conversation is not said to be back
    back = sorted(r.role for r in after if r.state == RUNNING and lost.get((r.organisation, r.role)) == r.conversation)
    return back


def _first(kept: Iterable[Row], row: Row) -> str:
    """The conversation this process, by pid and start time, was first seen running, under any
    name. A session can write its own live file, so a new name or conversation never resets it."""
    if not row.pid:
        return row.conversation
    # RULE: a process stays bound to its first conversation under any name
    before = next((r for r in kept if r.pid and (r.pid, r.started) == (row.pid, row.started)), None)
    return (before.first or before.conversation) if before else row.conversation


def _gone(row: Row, look: Look) -> str:
    """How a session that was running and is no longer left: lost with the machine or its tmux
    server, else ended on purpose. A session out of tmux is never lost: a closed window and a
    crash look the same, and what can't be told apart is never brought back."""
    # RULE: a changed boot id marks every running row lost
    if row.boot and row.boot != look.boot:
        return LOST
    # RULE: a session whose tmux server is gone is lost
    if row.kind == TMUX and not look.server_up(row.server):
        return LOST
    return ENDED


# -- the bridge's own look at a live session -----------------------------------------------


class Proc(Protocol):
    """What the kernel says of a process; each is None when it is gone or can't be read."""

    def exe(self, pid: int) -> str | None: ...
    def cwd(self, pid: int) -> str | None: ...
    def start(self, pid: int) -> str | None: ...
    def tmux(self, pid: int) -> str | None: ...
    def own(self, pid: int) -> str | None: ...
    def socket_owned(self, path: str) -> bool: ...


class _Kernel:
    """The real /proc, and Claude Code's own live file for each pid."""

    def __init__(self, live: Path) -> None:
        self.live = live

    def own(self, pid: int) -> str | None:
        """The conversation in the live file named after `pid`, the one Claude Code writes."""
        try:
            found = json.loads((self.live / f"{pid}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return str(found.get("sessionId") or "") if isinstance(found, dict) and found.get("pid") == pid else None

    def exe(self, pid: int) -> str | None:
        try:
            return os.readlink(f"/proc/{pid}/exe")
        except OSError:
            return None

    def cwd(self, pid: int) -> str | None:
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return None

    def start(self, pid: int) -> str | None:
        return lineage.start_ticks(pid)

    def tmux(self, pid: int) -> str | None:
        try:
            return tmux_server(Path(f"/proc/{pid}/environ").read_bytes())
        except OSError:
            return None

    def socket_owned(self, path: str) -> bool:
        return owners_socket(path)


PROC: Proc = _Kernel(Path.home() / ".claude" / "sessions")


def tmux_server(environ: bytes) -> str:
    """The tmux server a process was started under, as "socket,pid", from its environment as
    the kernel holds it; empty when it runs out of tmux."""
    for entry in environ.split(b"\0"):
        if entry.startswith(b"TMUX="):
            socket, _, rest = entry[5:].decode(errors="replace").partition(",")
            return f"{socket},{rest.partition(',')[0]}" if socket and rest else ""
    return ""


def owners_socket(path: str, uid: int | None = None, lstat: Callable[[str], os.stat_result] = os.lstat) -> bool:
    """Whether `path` is a socket the owner (`uid`, by default this process's user) owns, in a
    folder the owner owns and only the owner can use (mode 0700), as tmux lays out its own.
    Links are not followed, so neither the socket nor its folder can point elsewhere."""
    if not os.path.isabs(path):
        return False
    try:
        sock, folder = lstat(path), lstat(os.path.dirname(path))
    except OSError:
        return False
    owner = os.getuid() if uid is None else uid
    # RULE: a socket owned by another user is ignored
    if not _owned(sock, owner, stat.S_ISSOCK):
        return False
    # RULE: a socket in a folder others can write is ignored
    return _owned(folder, owner, stat.S_ISDIR) and stat.S_IMODE(folder.st_mode) == 0o700


def _owned(found: os.stat_result, owner: int, kind: Callable[[int], bool]) -> bool:
    """Whether `found` is of the `kind` asked for (a socket, a folder) and `owner` owns it."""
    return kind(found.st_mode) and found.st_uid == owner


def server_up(key: str) -> bool:
    """Whether the tmux server `key` ("socket,pid") still runs: its socket is there and its pid
    lives."""
    socket, _, pid = key.rpartition(",")
    return bool(socket) and pid.isdigit() and Path(socket).is_socket() and procs.alive(int(pid))


def boot_id() -> str:
    """The kernel's id for this boot; a restart gives a new one. Empty where there is none."""
    try:
        return BOOT_ID.read_text(encoding="ascii").strip()
    except OSError:
        return ""


def claude_versions(home: Path) -> Path | None:
    """The folder the owner's installed Claude Code runs from, when it is Claude Code's own
    versions folder under `home`, which sessions may not write; else None, and nothing is
    checked."""
    found = procs.find("claude")
    if found is None:
        return None
    folder = Path(os.path.realpath(found)).parent
    return folder if folder == Path(os.path.realpath(home / VERSIONS)) else None


def exe_outside(raw: str, versions: Path) -> str:
    """Why the program file `raw`, as the kernel names it, is not Claude Code; empty when it
    is. It must fall inside `versions` both as written and after following links."""
    # RULE: a replaced program fails closed and says so
    if raw.endswith(" (deleted)"):
        return "its program was replaced"
    base = Path(os.path.realpath(versions))
    lexical, real = Path(os.path.normpath(raw)), Path(os.path.realpath(raw))
    # RULE: a copied program named claude is not checked
    if not (lexical.is_relative_to(base) and real.is_relative_to(base)) or lexical == base:
        return "its program is not Claude Code"
    return ""


def vouch(
    d: dict[str, Any],
    proc: Proc,
    known: Callable[[dict[str, Any]], bool],
    home: str,
    home_allowed: bool,
    versions: Path | None,
) -> Vouched:
    """The bridge's own look at the live session `d`. It is checked only when its pid runs,
    started when the live file says, runs Claude Code, and works in the live file's folder,
    which is a real path the org chart knows, or the home folder when the owner allows it."""
    pid = _pid(d)
    started = proc.start(pid) if pid else None
    # RULE: a planted live file with a dead pid is never restorable
    if started is None or str(d.get("procStart") or "") != started:
        return Vouched("its process is not running")
    why = _why(d, proc, pid, versions) or _place_why(d, known, home, home_allowed)
    server, distrust = _server(proc, pid)
    return Vouched(why or distrust, str(pid), started, server)


def _server(proc: Proc, pid: int) -> tuple[str, str]:
    """The tmux server the process runs under, and why it is not trusted. A server whose
    socket, the part before the first comma, is not the owner's is dropped, so nothing is ever
    restored onto it."""
    server = proc.tmux(pid) or ""
    # RULE: a session whose tmux socket is not the owner's is not checked
    if server and not proc.socket_owned(server.partition(",")[0]):
        return "", "its tmux socket is not the owner's"
    return server, ""


def _why(d: dict[str, Any], proc: Proc, pid: int, versions: Path | None) -> str:
    """Why the running process is not Claude Code working in the live file's folder."""
    return (
        _program_why(proc.exe(pid), versions)
        or _folder_why(str(d.get("cwd") or ""), proc.cwd(pid))
        or _own_why(d, proc, pid)
    )


def _own_why(d: dict[str, Any], proc: Proc, pid: int) -> str:
    """Why the live file is not the process's own: Claude Code names it after the pid, and any
    other file there could be planted."""
    # RULE: a live file not named after its pid is not checked
    if proc.own(pid) != str(d.get("sessionId") or ""):
        return "its live file is not its own"
    return ""


def _pid(d: dict[str, Any]) -> int:
    """The live file's pid, or 0 when it names none a process could have."""
    given = d.get("pid")
    return given if isinstance(given, int) and not isinstance(given, bool) and given > 1 else 0


def _program_why(raw: str | None, versions: Path | None) -> str:
    return "its program is not Claude Code" if raw is None or versions is None else exe_outside(raw, versions)


def _folder_why(folder: str, cwd: str | None) -> str:
    """Why the process does not work in the live file's folder, which must be a real path."""
    # RULE: a session working outside its live file folder is not checked
    if not folder or folder != os.path.realpath(folder) or cwd is None or os.path.realpath(cwd) != folder:
        return "it does not work in its folder"
    return ""


def _place_why(d: dict[str, Any], known: Callable[[dict[str, Any]], bool], home: str, home_allowed: bool) -> str:
    folder = str(d.get("cwd") or "")
    # RULE: a row in a folder the org chart does not know is not restorable
    if not (known(d) or (home_allowed and folder == home)):
        return "its folder is not a repository the org chart knows"
    return ""


def dump(rows: Iterable[Row]) -> str:
    return HEADER + tomli_w.dumps({"session": [asdict(r) for r in rows]})


def read(path: Path) -> list[Row]:
    """The rows in the file at `path`; none when it is missing. A row missing a field is skipped."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    try:
        found = tomllib.loads(text).get("session", [])
    except tomllib.TOMLDecodeError as exc:
        raise Unreadable(
            f"{path} cannot be read ({exc}). The bridge writes it again at its next look: remove it, "
            "then wait a few seconds"
        ) from exc
    return [
        _from(r)
        for r in found
        # RULE: an old file without the new fields still reads
        if isinstance(r, dict) and set(REQUIRED) <= set(r)
    ]


def socket_of(path: Path | None, conversation: str) -> str | None:
    """The tmux socket the sessions file at `path` recorded for `conversation`, for a call
    aimed at its pane (design v3.5 k7); None, so tmux's default server, when there is none."""
    try:
        rows = read(path) if path is not None else []
    except (OSError, Unreadable):
        return None
    found = next((r for r in rows if r.conversation == conversation), None)
    return tmuxing.recorded(found.server) if found else None


def _from(r: dict[str, Any]) -> Row:
    """A row from the file; a field it lacks takes its default."""
    return Row(**{k: str(r[k]) for k in FIELDS if k in r})


def write(path: Path, rows: Iterable[Row]) -> bool:
    """Write `rows` as the whole file, owner-only, unless it already says that; whether it wrote."""
    text = dump(rows)
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except FileNotFoundError:
        pass
    safefile.private_folder(path.parent, narrow=False)
    safefile.replace(path, text)
    return True
