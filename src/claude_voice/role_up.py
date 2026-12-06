"""Bring back a role whose session ended: `cv up <role>` (docs/recovery.md, #602).

It wakes the role's own background session with a bare `claude --bg --resume`, so Claude Code
puts back the name, settings and model `start_role` gave it. Any other flag makes Claude Code
start a copy instead; this was seen with Claude Code 2.1.335. It passes `start_role`'s checks,
and wakes a role only while its settings are still those it started with.
It refuses whenever it cannot tell that the role is not running, so one conversation never
runs twice.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import doctor, permissions, role_lock, role_start, roster, tmuxing, transcript_files, transcripts

#: A conversation id as Claude Code writes it.
CONVERSATION = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
#: The suffix the bridge adds to a role's name when that name is already taken.
TAKEN_SUFFIX = re.compile(r"-[0-9a-f]{4}")
#: How long cv up waits for the session to show as running, holding the role's lock.
WAIT_SECONDS = 30.0
POLL_SECONDS = 0.5
#: How long Claude Code may take to list its sessions, or to start one.
AGENTS_SECONDS = 15.0
START_SECONDS = 60.0
#: Paths of the bridge's records; the role's folder must refuse writes to them first.
RECORDS = ("claude-voice/bridge.db", "claude-voice/sessions.toml")
STATE = Path(".local/state/claude-voice")
#: The bridge's store, under the home folder: each role's record, and the settings it started with.
RECORD_DB = STATE / "bridge.db"

Run = Callable[[list[str], str, float], tuple[int, str, str]]


class Refused(Exception):
    """cv up did not start the role; the text says why and what to do."""


@dataclass(frozen=True)
class Record:
    """What the bridge recorded when it started the role."""

    name: str
    id: str
    folder: str


#: Why waking the role would pass the worker cap, or None when it may wake.
Cap = Callable[[Record], str | None]


def _no_cap_given(record: Record) -> str:
    return f"cv up was given no way to count the running sessions, so {record.name} is not woken"


def _run(argv: list[str], cwd: str, timeout: float) -> tuple[int, str, str]:
    done = subprocess.run(  # noqa: S603 - a list, never a shell
        argv,
        cwd=cwd,
        env=transcripts.clean_env(os.environ),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return done.returncode, done.stdout, done.stderr


@dataclass
class Machine:
    """What cv up reads and runs. The command line passes the real ones; tests pass fakes."""

    home: Path
    table: dict[str, dict[str, Any]]
    host: doctor.Host
    cli: str
    live: Callable[[], list[dict[str, Any]]]
    run: Run = _run
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    projects: Path = field(default=transcript_files.PROJECTS_DIR)
    model: str | None = None  # today's [sessions] model from the bridge settings
    cap: Cap = _no_cap_given  # a machine that cannot count its sessions wakes nothing


class _Settings:
    """The store's settings, read without ever writing to it."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def get_setting(self, key: str) -> Any:
        if not self.path.is_file():
            return None
        db = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        except sqlite3.Error:
            return None
        finally:
            db.close()
        return json.loads(row[0]) if row else None


def recorded(role: str, start: role_start.Start, store: _Settings) -> Record:
    """The role's record, accepted only when it names this role's name, a conversation id and
    the role's own real folder. Nothing from the record reaches the command unchecked."""
    held = store.get_setting(f"role:{role}")
    if not isinstance(held, dict):
        raise Refused(f"the bridge has no record of starting {role}; start it with start_role instead")
    name, conversation, folder = str(held.get("name", "")), str(held.get("id", "")), str(held.get("folder", ""))
    # RULE: cv up takes only the role's own name from the record
    if name != start.name and not (name.startswith(start.name) and TAKEN_SUFFIX.fullmatch(name[len(start.name) :])):
        raise Refused(f"the record of {role} names a session {name!r}, which is not that role's name")
    # RULE: cv up takes only a conversation id from the record
    if not CONVERSATION.fullmatch(conversation):
        raise Refused(f"the record of {role} holds no conversation id")
    # RULE: cv up resumes only in the role's own folder
    if folder != os.path.realpath(start.folder):
        raise Refused(f"the record of {role} names {folder}, not the role's folder {start.folder}")
    # RULE: cv up wakes a role only with the settings it was started with
    if held.get("settings_sha256") != start.fingerprint:
        raise Refused(
            f"{role}'s settings changed since it started, or its record predates the check. "
            "Start it fresh with start_role"
        )
    _same_model(role, held, start)
    _same_mode(role, held, start)
    return Record(name=name, id=conversation, folder=folder)


def _same_model(role: str, held: dict[str, Any], start: role_start.Start) -> None:
    # RULE: a role started before model pins is not woken
    if "model" not in held:
        raise Refused(f"{role} was started before model pins; start it fresh with start_role")
    # RULE: cv up wakes a role only on the model it was started on
    if held["model"] != start.model:
        raise Refused(
            f"{role}'s model changed since it started: {held['model'] or 'none chosen'}, "
            f"now {start.model or 'none chosen'}. Start it fresh with start_role"
        )


def _same_mode(role: str, held: dict[str, Any], start: role_start.Start) -> None:
    # RULE: a role started before mode pins is not woken
    if "permission_mode" not in held:
        raise Refused(f"{role} was started before permission mode pins; start it fresh with start_role")
    # RULE: cv up wakes a role only in the permission mode it was started in
    if held["permission_mode"] != start.mode:
        raise Refused(
            f"{role}'s permission mode changed since it started: {held['permission_mode'] or 'none'}, "
            f"now {start.mode or 'none'}. Start it fresh with start_role"
        )


def _denies(file: Path) -> list[str]:
    try:
        return list(json.loads(file.read_text(encoding="utf-8")).get("permissions", {}).get("deny", []))
    except (OSError, ValueError, AttributeError):
        return []


def guarded(start: role_start.Start, record: Record, home: Path) -> None:
    """Refuse while the role's session could still write the record cv up trusts."""
    made = permissions.for_folder(permissions.load(), Path(record.folder), home=home)
    wanted = [rule for rule in made.deny if any(path in rule for path in RECORDS)]
    have = set(_denies(Path(record.folder) / permissions.SETTINGS)) | set(_denies_of(start.settings))
    # RULE: cv up refuses while the role's folder lacks the rules on the bridge's records
    if not wanted or not set(wanted) <= have:
        raise Refused(
            f"{record.folder} does not yet refuse sessions writing the bridge's records. "
            "Run `claude-voice permissions` first"
        )


def _denies_of(settings: str) -> list[str]:
    try:
        return list(json.loads(settings).get("permissions", {}).get("deny", []))
    except (ValueError, AttributeError):
        return []


def conversation_is_there(record: Record, projects: Path) -> None:
    """The conversation's transcript, written in the role's folder, must exist."""
    path = transcript_files.transcript_path(projects, record.folder, record.id)
    first: dict[str, Any] = {}
    try:
        # RULE: cv up reads only a transcript that is a plain file
        if stat.S_ISREG(path.lstat().st_mode):
            with path.open(encoding="utf-8") as lines:
                first = next((e for e in map(_entry, lines) if e.get("cwd")), {})
    except OSError:
        pass
    # RULE: cv up resumes only a conversation that was held in the role's folder
    if first.get("cwd") != record.folder:
        raise Refused(f"no conversation {record.id} was held in {record.folder}")


def _entry(line: str) -> dict[str, Any]:
    try:
        found = json.loads(line)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def agents(machine: Machine) -> list[dict[str, Any]]:
    """Claude Code's own list of running sessions. A failed run, no output, or anything but a
    list of entries that each carry a sessionId is a refusal: cv up never guesses that a
    session is gone. An empty list is an answer: nothing runs. An entry with no name is
    matched by its sessionId alone."""
    found = _listed(machine, [])
    if found is None:
        raise Refused("cannot tell whether the role is running, since `claude agents --json` did not say")
    return found


def _listed(machine: Machine, more: list[str]) -> list[dict[str, Any]] | None:
    """`claude agents --json`, as a list of entries that each carry a sessionId; None when it
    fails or answers anything else."""
    try:
        code, out, _ = machine.run([machine.cli, "agents", "--json", *more], str(machine.home), AGENTS_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    return _agents_from(code, out)


def _agents_from(code: int, out: str) -> list[dict[str, Any]] | None:
    """What `claude agents --json` answered, as a list of entries that each carry a sessionId."""
    try:
        found = json.loads(out)
    except ValueError:
        return None
    # RULE: cv up refuses when Claude Code's session list cannot be read
    if code or not isinstance(found, list):
        return None
    if not all(isinstance(e, dict) and "sessionId" in e for e in found):
        return None
    return found


def kept(record: Record, machine: Machine) -> None:
    """Refuse unless Claude Code keeps the conversation as a background session of the role's
    name. Only such a session has the options the bridge started it with saved, its settings
    among them, and gets them back when woken. A conversation the bridge started in a terminal
    window has none saved, and would come back without the role's settings."""
    found = _listed(machine, ["--all"]) or []
    entry = next((e for e in found if e.get("sessionId") == record.id), {})
    # RULE: cv up wakes only a conversation Claude Code keeps as a background session of the role's name
    if entry.get("kind") != "background" or entry.get("name") != record.name:
        raise Refused(
            f"Claude Code keeps no background session {record.name} for conversation {record.id}, "
            "so it would come back without the role's settings. Start the role again with start_role"
        )


def not_running(record: Record, machine: Machine) -> None:
    """Refuse when the conversation, or a session of the role's name, still runs."""
    running = [*machine.live(), *agents(machine)]
    # RULE: cv up never starts a role whose conversation or name is running
    if any(e.get("sessionId") == record.id or e.get("name") == record.name for e in running):
        raise Refused(f"{record.name} is running. Open it with: claude attach {record.name}")


def command(cli: str, record: Record) -> list[str]:
    """Wake the role's own background session. Claude Code keeps the options the bridge started it
    with (its name, settings and model) and puts them back. Any flag given here makes Claude Code
    start a copy instead (seen with 2.1.335), so none is given."""
    # RULE: cv up wakes the conversation with no flag that would make a copy
    return [cli, "--bg", "--resume", record.id]


def _seen(record: Record, machine: Machine) -> dict[str, Any] | None:
    return next(
        (e for e in machine.live() if e.get("name") == record.name and e.get("cwd") == record.folder),
        None,
    )


def stop_id(conversation: str, machine: Machine) -> str:
    """The id `claude stop` takes for a running conversation: Claude Code's own short id for it,
    or the start of the conversation id, which is what Claude Code uses, when it can't say."""
    try:
        listed = agents(machine)
    except Refused:
        listed = []
    return next((str(e["id"]) for e in listed if e.get("sessionId") == conversation and e.get("id")), conversation[:8])


def wait(role: str, record: Record, machine: Machine) -> list[str]:
    """What became of the start: the conversation running again, a copy of it, or not seen yet."""
    deadline = machine.clock() + WAIT_SECONDS
    while machine.clock() < deadline:
        found = _seen(record, machine)
        if found and found.get("sessionId") == record.id:
            return [f"{role} is back as {record.name}. Open it with: claude attach {record.name}"]
        # RULE: a copy of the conversation is never reported as the role coming back
        if found:
            copy = str(found.get("sessionId"))
            raise Refused(
                f"Claude Code started a copy of {role} as {copy}, not conversation {record.id}. "
                f"Stop one of them with: claude stop {stop_id(copy, machine)}"
            )
        machine.sleep(POLL_SECONDS)
    return [f"{role} was started, but is not yet seen running. Look with: cv peek {role}"]


def fresh_start(role: str, machine: Machine) -> str:
    """Whether a fresh start of `role` would pass start_role's checks. It only reads, and starts
    nothing; a refused resume tells the caller this, and never falls back to it."""
    try:
        role_start.checked(role, machine.table, machine.host, model=machine.model)
    except (LookupError, role_start.Refused) as exc:
        return f"A fresh start would not pass either: {str(exc).rstrip('.')}."
    return f"A fresh start would pass its checks: call start_role for {role} without resume."


def up(role: str, machine: Machine, store: Any = None) -> list[str]:
    """Bring `role` back, or refuse saying why. Returns the lines to print. `store` is where the
    bridge keeps its records; by default the bridge's database is read, and never written."""
    return wake(role, machine, store)[0]


def wake(role: str, machine: Machine, store: Any = None) -> tuple[list[str], Record]:
    """As `up`, and also the record of the conversation that was woken, so a task can be sent to
    that conversation's id alone."""
    store = store if store is not None else _Settings(machine.home / RECORD_DB)
    try:
        start = role_start.checked(role, machine.table, machine.host, model=machine.model)
    except (LookupError, role_start.Refused) as exc:
        raise Refused(str(exc).rstrip(".")) from None
    record = recorded(role, start, store)
    guarded(start, record, machine.home)
    conversation_is_there(record, machine.projects)
    try:
        # RULE: cv up and start_role share the role's one start lock
        with role_lock.held(machine.home, role):
            not_running(record, machine)
            kept(record, machine)
            why = machine.cap(record)
            # RULE: a resume at the worker cap is refused and wakes nothing
            if why:
                raise Refused(why)
            code, out, err = machine.run(command(machine.cli, record), record.folder, START_SECONDS)
            if code:
                raise Refused(f"Claude Code did not start {role}: {(err or out).strip()[-300:]}")
            return wait(role, record, machine), record
    except role_lock.Busy as exc:
        raise Refused(str(exc)) from None


# -- cv up --all: every session a crash took (#627) ------------------------------------------

#: A name tmux takes as a session name, and that a target can't read as something else:
#: no ':' or '.', which tmux reads as a window or pane, and no leading '-'.
TMUX_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
#: Words on a screen that waits for the owner before a resumed session can work.
SCREENS = ("Do you trust", "Enter to confirm")
PROMPT = "❯"

Tmux = Callable[[list[str]], tuple[int, str]]


@dataclass(frozen=True)
class Box:
    """What `cv up --all` reads and runs. The command line passes the real ones; tests pass fakes."""

    cli: str
    model: str | None
    skip: tuple[str, ...]
    projects: Path
    live: Callable[[], list[dict[str, Any]]]
    agents: Callable[[], list[dict[str, Any]] | None]
    run: Tmux
    cap: Callable[[], str | None]
    manager: Callable[[roster.Row], bool]
    records: Callable[[], list[dict[str, Any]]]  # the bridge's record of each role it started
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic


def order(rows: list[roster.Row], manager: Callable[[roster.Row], bool]) -> list[roster.Row]:
    """Managers first, so they can pick up the rest; then the oldest first."""
    return sorted(rows, key=lambda r: (not manager(r), r.last_seen))


def restore_command(cli: str, r: roster.Row, model: str, settings: str | None = None) -> list[str]:
    """Resume the row's conversation in a new tmux session, in its folder, under its name, on the
    owner's model, with the settings its role started with, if any. A list, never a shell line.
    No permission mode is given."""
    tail = [cli, "--resume", r.conversation, "-n", r.role, "--model", model]
    tail += ["--settings", settings] if settings is not None else []
    return tmuxing.argv("new-session", "-d", "-s", r.role, "-c", r.folder, "--", *tail)


def role_records(store: Any, table: dict[str, Any]) -> list[dict[str, Any]]:
    """The bridge's record of each role in `table` that it started."""
    found = (store.get_setting(f"role:{role}") for role in table)
    return [held for held in found if isinstance(held, dict)]


def started_settings(r: roster.Row, records: list[dict[str, Any]]) -> str | None:
    """The exact settings text the row's role started with, checked against the fingerprint the
    bridge recorded beside it; None for a session the bridge did not start as a role. Both come
    from the bridge's own record, which no session may write."""
    held = next((h for h in records if h.get("id") == r.conversation), None)
    if held is None:
        # RULE: a row named like a role but on another conversation is not resumed
        if any(h.get("name") == r.role for h in records):
            raise Refused("its record is for another conversation; start it again with start_role")
        return None
    text = held.get("settings")
    # RULE: a role recorded with settings never comes back without them
    if not isinstance(text, str):
        raise Refused("its record keeps no settings; start it again with start_role")
    # RULE: a resume passes settings only when they match the recorded fingerprint
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != held.get("settings_sha256"):
        raise Refused("its settings changed; start it again with start_role")
    return text


def _refusal(r: roster.Row, box: Box) -> str | None:
    """Why the row may not be brought back, from what the row and the settings say."""
    if r.role in box.skip:
        return "the owner skips it"
    # RULE: a name with a colon or dot is refused
    if not TMUX_NAME.fullmatch(r.role):
        return "tmux cannot take its name"
    # RULE: no session is restored when no model is set
    if not box.model:
        return "no model is set"
    # RULE: a row the bridge did not check is not restored
    if r.checked != "yes":
        return f"not checked: {r.why}" if r.why else "not checked"
    try:
        conversation_is_there(Record(r.role, r.conversation, r.folder), box.projects)
    except Refused:
        return "its conversation is gone"
    return None


def _busy(r: roster.Row, box: Box) -> str | None:
    """Why starting the row now would clash with what runs."""
    listed = box.agents()
    # RULE: when Claude Code cannot list its sessions nothing starts
    if listed is None:
        return "cannot tell whether it runs"
    if any(e.get("sessionId") == r.conversation or e.get("name") == r.role for e in [*box.live(), *listed]):
        return "it is already running"
    # RULE: a taken tmux name starts nothing
    if box.run(tmuxing.argv("has-session", "-t", f"={r.role}"))[0] == 0:
        return "the name is taken in tmux"
    return box.cap()


def _back(r: roster.Row, box: Box) -> str | None:
    """Wait until the session runs the same conversation under the same name, at its prompt.
    None when it is back; otherwise why it is not reported back."""
    deadline = box.clock() + WAIT_SECONDS
    while box.clock() < deadline:
        if any(e.get("sessionId") == r.conversation and e.get("name") == r.role for e in box.live()):
            return _screen(r, box)
        box.sleep(POLL_SECONDS)
    return f"started, but not seen running; look with cv peek {r.role}"


def _screen(r: roster.Row, box: Box) -> str | None:
    code, screen = box.run(tmuxing.argv("capture-pane", "-p", "-t", f"={r.role}:"))
    # RULE: a resumed session on a trust screen is reported as waiting
    if code or any(words in screen for words in SCREENS) or PROMPT not in screen:
        return f"waiting on a screen; look with cv peek {r.role}"
    return None


def _one(r: roster.Row, box: Box) -> str | None:
    """Bring one row back. None when it is back; otherwise why not."""
    why = _refusal(r, box) or _busy(r, box)
    if why:
        return why
    try:
        # RULE: a role comes back with the exact settings it was started with
        settings = started_settings(r, box.records())
    except Refused as exc:
        return str(exc)
    if box.run(restore_command(box.cli, r, box.model or "", settings))[0]:
        return "tmux did not start it"
    return _back(r, box)


def up_all(rows: list[roster.Row], box: Box) -> str:
    """Bring back every lost row, and say on one line what came back and what did not."""
    lost = order([r for r in rows if r.state == roster.LOST], box.manager)
    if not lost:
        return "No session was lost."
    nots = [(r.role, why) for r in lost if (why := _one(r, box))]
    return _report(len(lost) - len(nots), nots)


def _report(done: int, nots: list[tuple[str, str]]) -> str:
    """One line: how many came back, then each one that did not, with its reason."""
    said = f"{done} session{'' if done == 1 else 's'} back."
    if nots:
        said += f" {len(nots)} not: " + ", ".join(f"{name} ({why})" for name, why in nots) + "."
    return said


def tmux(argv: list[str]) -> tuple[int, str]:
    """Run tmux, or Claude Code's session list, from the home folder; its exit code and output."""
    try:
        code, out, _ = _run(argv, str(Path.home()), AGENTS_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return code, out


def listed_agents(cli: str, run: Tmux = tmux) -> Callable[[], list[dict[str, Any]] | None]:
    """Claude Code's own list of running sessions, read when asked; None when it can't be read."""
    return lambda: _agents_from(*run([cli, "agents", "--json"]))
