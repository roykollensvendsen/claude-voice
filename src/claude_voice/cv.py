"""cv: the sessions file read from a terminal, the same locally and over SSH (docs/recovery.md).

`cv ls` lists every role and what it is doing; `cv peek <role>` shows the last lines of its
tmux pane. Neither changes anything: a pane is only read, never typed into. `cv up <role>`
brings back a role the bridge started, whose session ended. `cv claim <repo> <issue>` and
`cv release <repo> <issue>` hold or let go of an issue for the role this terminal runs in.
`cv free <repo> <issue> --reason <why>` lets a manager role free any role's claim.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import (
    claims_door,
    config,
    doctor,
    events,
    hook_records,
    org,
    phone_hook,
    procs,
    role_start,
    role_up,
    roles,
    roster,
    tmuxing,
    transcript_files,
    worker_cap,
)

WIDTH = 39  # a line of `cv ls` stays under 40 characters, to fit a phone
ORGANISATION_WIDTH = 10
PEEK_LINES = 20
STATES = {"busy": "busy", "shell": "busy", "idle": "idle", "waiting": "needs you"}
GONE = "gone"
NO_FILE = (
    "cv: there is no sessions file at {path} yet. The bridge writes it while it runs; "
    "see whether it does with: systemctl --user status claude-voice\n"
)

Run = Callable[[list[str]], str]


class Refused(Exception):
    """cv cannot answer; the message says why and what to do next."""


def _tmux(command: list[str]) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=5).stdout


def _clip(text: str, width: int) -> str:
    # RULE: a cv ls line fits a phone in 40 characters
    return text if len(text) <= width else text[: width - 1] + "…"


def state(row: roster.Row, live: Mapping[str, dict[str, Any]]) -> str:
    """What the role is doing, by its conversation's running session; gone when none runs it."""
    found = live.get(row.conversation)
    return GONE if found is None else STATES.get(str(found.get("status")), "busy")


def lines(rows: list[roster.Row], live: Mapping[str, dict[str, Any]]) -> list[str]:
    """One line per role: its organisation, its role and its state, in columns."""
    if not rows:
        return []
    rows = sorted(rows, key=lambda r: (r.organisation, r.role))
    states = [state(r, live) for r in rows]
    org_width = min(max(len(r.organisation) for r in rows), ORGANISATION_WIDTH)
    role_width = min(max(len(r.role) for r in rows), WIDTH - org_width - max(map(len, states)) - 2)
    return [
        f"{_clip(r.organisation, org_width):<{org_width}} {_clip(r.role, role_width):<{role_width}} {s}"
        for r, s in zip(rows, states, strict=True)
    ]


def pick(rows: list[roster.Row], wanted: str) -> roster.Row:
    """The row `wanted` names: a role, or `<organisation>/<role>`. Raises Refused."""
    organisation, _, role = wanted.rpartition("/")
    found = [r for r in rows if r.role == role and organisation in ("", r.organisation)]
    if not found:
        raise Refused(f"no role {wanted!r} in the sessions file. `cv ls` lists them")
    if len(found) > 1:
        names = ", ".join(f"{r.organisation}/{r.role}" for r in found)
        raise Refused(f"{wanted!r} is a role in more than one organisation: {names}. Name one of them")
    return found[0]


def pane(target: str) -> str:
    """The pane id in a tmux place as Claude Code writes it (`session:@window.%pane`)."""
    tail = target.rpartition(".")[2]
    return tail if tail.startswith("%") else target


def peek(row: roster.Row, live: Mapping[str, dict[str, Any]], run: Run) -> list[str]:
    """The last lines of the role's tmux pane, read without attaching. Raises Refused."""
    found = live.get(row.conversation)
    if found is None:
        raise Refused(
            f"{row.role} is not running, so there is nothing to show. "
            f"To bring it back: cd {row.folder} && claude --resume {row.conversation}"
        )
    target = str(found.get("tmux") or "")
    if not target:
        raise Refused(f"{row.role} is running, but not in tmux, so cv cannot show it. Look at its own terminal")
    # RULE: cv peek reads the pane on the tmux server the sessions file recorded
    socket = tmuxing.recorded(row.server)
    try:
        screen = run(tmuxing.argv("capture-pane", "-p", "-J", "-t", pane(target), socket=socket))
    except (OSError, subprocess.SubprocessError) as exc:
        said = str(getattr(exc, "stderr", "") or exc).strip()
        raise Refused(f"tmux could not show {row.role} ({said}). See whether it still runs with `cv ls`") from exc
    return screen.rstrip("\n").splitlines()[-PEEK_LINES:]


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or Path.home())


def _every_role_builds(_record: role_up.Record) -> bool:
    return True


def builds_in(folders: list[Path]) -> Callable[[role_up.Record], bool]:
    """Whether a role builds, by the org files in `folders`, read at each wake as the bridge reads them."""

    def builds(record: role_up.Record) -> bool:
        role = org.load(folders).place(record.folder, [record.name]).role
        # RULE: a role the org chart cannot place counts as a builder at cv up
        return role is None or role.builds()

    return builds


def capped(
    cap: int | None,
    counted: Callable[[], list[int]],
    live: Callable[[], list[dict[str, Any]]],
    *,
    builds: Callable[[role_up.Record], bool] = _every_role_builds,
) -> role_up.Cap:
    """The worker cap as `cv up` checks it. It cannot tell which running sessions coordinate,
    as the bridge can, so it counts every Claude Code session. Only a builder is held back."""

    def check(record: role_up.Record) -> str | None:
        # RULE: cv up wakes a role that does not build even at the cap
        if cap is None or not builds(record):
            return None
        # RULE: cv up counts every Claude Code session against the cap
        return worker_cap.refusal(cap, counted(), worker_cap.names(live()))

    return check


def org_folders(repos: config.Config) -> list[Path]:
    """The folders whose org files the bridge reads: its own clone, then each project folder."""
    root = Path(os.environ.get("CLAUDE_VOICE_ROOT", "~/src")).expanduser()
    return org.known_folders(root, [repos.paths.claude_voice])


def _counted() -> list[int]:
    return worker_cap.running(hook_records.claude_check(procs.claude_copies()))


def _live(home: Path) -> Callable[[], list[dict[str, Any]]]:
    return lambda: events.read_live(home / ".claude" / "sessions")


def machine(home: Path) -> role_up.Machine:
    """The real computer, as `cv up` reads and runs it."""
    repos = config.load(config.FILE, own_clone=roles.own_clone())
    return role_up.Machine(
        home=home,
        table=role_start.table(repos, roles.USER_FILE),
        host=doctor.RealHost(),
        cli=procs.claude_or_fail(),
        live=_live(home),
        model=repos.sessions.model,
        cap=capped(repos.sessions.max_workers, _counted, _live(home), builds=builds_in(org_folders(repos))),
    )


def up(role: str, home: Path, make: Callable[[Path], role_up.Machine] = machine) -> int:
    """`cv up <role>`: bring the role back, or say why not."""
    try:
        out = role_up.up(role, make(home))
    except (role_up.Refused, RuntimeError) as exc:
        sys.stderr.write(f"cv: {str(exc).rstrip('.')}.\n")
        return 1
    for line in out:
        sys.stdout.write(line + "\n")
    return 0


def recovery_box(home: Path) -> role_up.Box:
    """The real computer, as `cv up --all` reads and runs it."""
    cfg = config.load(config.FILE, own_clone=roles.own_clone())
    root = Path(os.environ.get("CLAUDE_VOICE_ROOT", "~/src")).expanduser()
    chart = org.load(org.known_folders(root, [cfg.paths.claude_voice, *(p.cwd for p in cfg.plugins)]))
    cli = procs.claude_or_fail()

    def manager(r: roster.Row) -> bool:
        found = chart.programme(r.organisation)
        return found is not None and any(x.code == "manager" and r.role in x.sessions for x in found.roles)

    cap = capped(cfg.sessions.max_workers, _counted, _live(home))
    table = role_start.table(cfg, roles.USER_FILE)
    store = role_up._Settings(home / role_up.RECORD_DB)  # read-only: cv up never writes the store
    return role_up.Box(
        cli=cli,
        model=cfg.sessions.model,
        skip=cfg.recovery.skip,
        projects=transcript_files.PROJECTS_DIR,
        live=_live(home),
        agents=role_up.listed_agents(cli),
        run=role_up.tmux,
        cap=lambda: cap(role_up.Record("", "", "")),  # the count is the same for every session
        manager=manager,
        records=lambda: role_up.role_records(store, table),
    )


def up_all(home: Path, make: Callable[[Path], role_up.Box] = recovery_box) -> int:
    """`cv up --all`: bring back every session a crash took, and say so on one line."""
    path = home / roster.FILE.relative_to("~")
    try:
        said = role_up.up_all(roster.read(path), make(home))
    except (roster.Unreadable, config.ConfigError, RuntimeError) as exc:
        sys.stderr.write(f"cv: {str(exc).rstrip('.')}.\n")
        return 1
    sys.stdout.write(said + "\n")
    return 0


def claim(do: str, repo: str, issue: int, files: list[str], reason: str | None = None) -> int:
    """`cv claim`, `cv release` and `cv free`: ask the bridge's claims door, as the role this
    terminal runs in. Only a manager role's `free` is answered, and it carries a reason."""
    path = phone_hook.claims_socket()
    request: dict[str, object] = {"do": do, "repo": repo, "issue": issue, "files": files}
    if reason is not None:
        request["reason"] = reason
    said = claims_door.ask(path, request) if path else {"ok": False, "say": claims_door.NO_BRIDGE}
    if said["ok"]:
        sys.stdout.write(f"{said['say']}\n")
    else:
        sys.stderr.write(f"cv: {said['say']}\n")
    # RULE: a refused claim says why and exits with an error
    return 0 if said["ok"] else 1


def _door_commands(sub: Any) -> None:
    """`cv claim`, `cv release` and `cv free`, each naming a repository and an issue."""
    doors = (
        ("claim", "claim an issue for this role"),
        ("release", "release this role's claim"),
        ("free", "free any role's claim, from a manager role"),
    )
    for do, said in doors:
        door = sub.add_parser(do, help=said)
        door.add_argument("repo", help="the repository, as owner/name")
        door.add_argument("issue", type=int, help="the issue's number")
        if do == "claim":
            door.add_argument("--file", action="append", default=[], help="a file the work expects to touch")
        if do == "free":
            door.add_argument("--reason", required=True, help="why the claim is freed; it is logged")


def main(
    argv: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    run: Run = _tmux,
    make: Callable[[Path], role_up.Machine] = machine,
    make_all: Callable[[Path], role_up.Box] = recovery_box,
) -> int:
    """Parse arguments and answer. Returns a process exit code."""
    home = _home(os.environ if env is None else env)
    parser = argparse.ArgumentParser(prog="cv", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ls", help="list every role and what it is doing")
    peek_cmd = sub.add_parser("peek", help="show the last lines of a role's tmux pane")
    peek_cmd.add_argument("role", help="a role, or <organisation>/<role>")
    up_cmd = sub.add_parser("up", help="bring back a role the bridge started, or with --all every lost session")
    up_cmd.add_argument("role", nargs="?", help="a role from the roles file, such as builder")
    up_cmd.add_argument("--all", action="store_true", help="every session a crash took, that the bridge checked")
    _door_commands(sub)
    parsed = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if parsed.command == "up":
        # RULE: cv up takes a role or all never both
        if bool(parsed.all) == bool(parsed.role):
            parser.error("cv up takes a role, or --all")
        return up_all(home, make_all) if parsed.all else up(parsed.role, home, make)
    if parsed.command in ("claim", "release", "free"):
        return claim(
            parsed.command, parsed.repo, parsed.issue, getattr(parsed, "file", []), getattr(parsed, "reason", None)
        )
    return read(parsed, home, run)


def read(parsed: argparse.Namespace, home: Path, run: Run) -> int:
    """`cv ls` and `cv peek`: answer from the sessions file, changing nothing."""
    path = home / roster.FILE.relative_to("~")
    try:
        rows = roster.read(path)
        if not path.exists():
            sys.stderr.write(NO_FILE.format(path=path))
            return 1
        live = {str(d.get("sessionId")): d for d in events.read_live(home / ".claude" / "sessions")}
        out = lines(rows, live) if parsed.command == "ls" else peek(pick(rows, parsed.role), live, run)
    except (roster.Unreadable, Refused) as exc:
        sys.stderr.write(f"cv: {exc}.\n")
        return 1
    for line in out:
        sys.stdout.write(line + "\n")
    return 0


def entry() -> None:
    sys.exit(main())


if __name__ == "__main__":
    entry()
