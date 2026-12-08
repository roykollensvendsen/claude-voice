"""`cv up <role>`: an ended role comes back in its own conversation, or cv up says why not (#602)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp.client import Client
from test_roles import NoGitHubHost, ReadyHost, Starter, bridge, ready_clone, world  # noqa: F401 - world is a fixture

from claude_voice import cv, permissions, role_start, role_up, transcript_files
from claude_voice.store import Store

ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
OTHER = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
CLI = "/usr/bin/claude"


class Claude:
    """Stands in for Claude Code: `claude agents --json`, and a start that shows up as running."""

    def __init__(self, live, agents="[]", becomes=ID, name="builder", kept=None):
        self.live, self.agents, self.becomes, self.name = live, agents, becomes, name
        held = {"sessionId": ID, "name": name, "kind": "background", "state": "done"}
        self.kept = json.dumps([held]) if kept is None else kept
        self.starts = []

    def __call__(self, argv, cwd, timeout):
        if argv[1:] == ["agents", "--json", "--all"]:
            return 0, self.kept, ""
        if argv[1:] == ["agents", "--json"]:
            if isinstance(self.agents, Exception):
                raise self.agents
            return (1, "", "") if self.agents is None else (0, self.agents, "")
        self.starts.append((argv, cwd))
        if self.becomes:  # Claude Code wakes the session under the name it saved
            self.live.append({"sessionId": self.becomes, "name": self.name, "cwd": cwd})
        return 0, "", ""


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def _home():
    return Path.home()  # every test gets a home of its own


def _state():
    return _home() / role_up.STATE


def keep(folder, name="builder", conversation=ID, spec=None, **more):
    """The record start_role writes, with the fingerprint of the settings the role started with."""
    start = role_start.checked("builder", {"builder": spec or {"folder": folder}}, ReadyHost())
    held = {"name": name, "id": conversation, "pid": 1, "started": 0, "folder": folder}
    held = {**held, "settings_sha256": start.fingerprint, "model": None, "permission_mode": None, **more}
    Store(_state() / "bridge.db").set_setting("role:builder", held)


def guard(folder):
    """The role's folder has the shipped permission rules, as `claude-voice permissions` writes them."""
    rules = permissions.for_folder(permissions.load(), Path(folder), home=_home())
    (Path(folder) / ".claude").mkdir(exist_ok=True)
    (Path(folder) / permissions.SETTINGS).write_text(
        json.dumps({"permissions": {"deny": rules.deny}}), encoding="utf-8", newline=""
    )


def converse(folder, conversation=ID, cwd=None):
    path = transcript_files.transcript_path(_home() / ".claude" / "projects", folder, conversation)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "summary"}, {"type": "user", "cwd": cwd or folder, "sessionId": conversation}]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8", newline="")


@pytest.fixture
def place():
    """The builder's folder, with a space and a $ in its name, recorded, guarded and with its conversation."""
    folder = _home() / "work $dir" / "the clone"
    folder.mkdir(parents=True)
    real = os.path.realpath(folder)
    keep(real)
    guard(real)
    converse(real)
    return real


def machine(place, claude=None, host=None, live=None, table=None, cap=lambda record: None):
    live = [] if live is None else live
    clock = Clock()
    return role_up.Machine(
        home=_home(),
        table=table or {"builder": {"folder": place}},
        host=host or ReadyHost(),
        cli=CLI,
        live=lambda: live,
        run=claude or Claude(live),
        sleep=clock.sleep,
        clock=clock,
        projects=_home() / ".claude" / "projects",
        cap=cap,
    )


def refused(place, **kw):
    with pytest.raises(role_up.Refused) as caught:
        role_up.up("builder", machine(place, **kw))
    return str(caught.value)


def test_an_ended_role_comes_back_in_its_own_conversation_in_its_own_folder(place):
    live = []
    claude = Claude(live)
    out = role_up.up("builder", machine(place, claude=claude, live=live))
    (argv, cwd), *more = claude.starts
    assert argv == [CLI, "--bg", "--resume", ID] and cwd == place and not more
    assert out == ["builder is back as builder. Open it with: claude attach builder"]


def test_cv_up_wakes_the_conversation_with_no_flag_that_would_make_a_copy(place):
    """Claude Code 2.1.335 puts back the name, settings and model the session was started with.
    Given any flag beside --resume, it starts a copy under a new id instead."""
    table = {"builder": {"folder": place, "model": "opus", "effort": "high"}}
    keep(place, spec=table["builder"])
    live = []
    claude = Claude(live)
    role_up.up("builder", machine(place, claude=claude, live=live, table=table))
    assert claude.starts[0][0] == [CLI, "--bg", "--resume", ID]


def test_the_retired_approver_is_not_brought_back(place):
    claude = Claude([])
    with pytest.raises(role_up.Refused, match="retired"):
        role_up.up("approver", machine(place, claude=claude, table={"approver": {"folder": place}}))
    assert claude.starts == []


def test_a_guarded_role_is_not_brought_back_while_something_it_needs_is_missing(place):
    said = refused(place, host=NoGitHubHost(), table={"builder": {"folder": place, "guard": True, "upstream": "o/r"}})
    assert "GitHub CLI" in said


def test_a_role_whose_settings_file_is_refused_is_not_brought_back(place):
    gone = _state() / "roles" / "gone.json"
    said = refused(place, table={"builder": {"folder": place, "settings": str(gone)}})
    assert "gone.json" in said


def test_an_unknown_role_is_refused_naming_the_roles_there_are(place):
    with pytest.raises(role_up.Refused, match="builder"):
        role_up.up("nobody", machine(place))


def test_a_role_the_bridge_never_started_is_refused(place):
    Store(_state() / "bridge.db").clear_setting("role:builder")
    assert "no record" in refused(place)


def test_cv_up_takes_only_the_role_s_own_name_from_the_record(place):
    keep(place, name="someone-else")
    assert "not that role's name" in refused(place)


def test_a_recorded_name_with_the_bridges_taken_suffix_is_accepted(place):
    keep(place, name="builder-a1b2")
    live = []
    claude = Claude(live, name="builder-a1b2")
    out = role_up.up("builder", machine(place, claude=claude, live=live))
    assert out == ["builder is back as builder-a1b2. Open it with: claude attach builder-a1b2"]


@pytest.mark.parametrize("name", ["builder-a1b2x", "builder-ZZZZ", "builder;x", "xbuilder"])
def test_a_recorded_name_with_anything_else_after_the_roles_name_is_refused(place, name):
    keep(place, name=name)
    assert "not that role's name" in refused(place)


@pytest.mark.parametrize("conversation", ["", "not-an-id", ID.upper(), ID + "x", "--settings"])
def test_cv_up_takes_only_a_conversation_id_from_the_record(place, conversation):
    keep(place, conversation=conversation)
    assert "no conversation id" in refused(place)


async def test_a_launched_role_s_record_keeps_the_fingerprint_of_the_settings_it_started_with(tmp_path, world):  # noqa: F811
    ready_clone(world)
    starter = Starter(world[2])
    async with Client(bridge(tmp_path, world, starter)) as c:
        await c.call_tool("start_role", {"role": "contribute"})
    held = Store(tmp_path / "b.db").get_setting("role:contribute")
    assert held["settings_sha256"] == hashlib.sha256(starter.calls[0]["settings"].encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    "fingerprint",
    [
        None,  # a record from before the check: fail closed
        "0" * 64,  # the role's settings changed since it started
    ],
)
def test_cv_up_wakes_a_role_only_with_the_settings_it_was_started_with(place, fingerprint):
    keep(place)
    held = Store(_state() / "bridge.db").get_setting("role:builder")
    if fingerprint is None:
        held.pop("settings_sha256")
    else:
        held["settings_sha256"] = fingerprint
    Store(_state() / "bridge.db").set_setting("role:builder", held)
    live = []
    claude = Claude(live)
    assert "Start it fresh with start_role" in refused(place, claude=claude, live=live)
    assert claude.starts == []


def test_a_changed_role_definition_is_not_woken(place):
    """The role started with its own settings file; the owner has since edited it and its pin."""
    own = _state() / "roles" / "builder.json"
    own.parent.mkdir(parents=True)

    def spec(text):
        own.write_text(text, encoding="utf-8", newline="")
        return {"folder": place, "settings": str(own), "settings_sha256": hashlib.sha256(text.encode()).hexdigest()}

    keep(place, spec=spec('{"permissions": {"deny": ["Bash(a:*)"]}}'))
    table = {"builder": spec('{"permissions": {"deny": ["Bash(b:*)"]}}')}
    live = []
    claude = Claude(live)
    assert "Start it fresh" in refused(place, claude=claude, live=live, table=table)
    assert claude.starts == []


def test_cv_up_resumes_only_in_the_role_s_own_folder(place):
    keep(str(_home()))
    assert "not the role's folder" in refused(place)


def test_cv_up_refuses_while_the_role_s_folder_lacks_the_rules_on_the_bridge_s_records(place):
    (Path(place) / permissions.SETTINGS).write_text(
        json.dumps({"permissions": {"deny": []}}), encoding="utf-8", newline=""
    )
    assert "claude-voice permissions" in refused(place)


def test_a_conversation_with_no_transcript_is_refused(place):
    transcript_files.transcript_path(_home() / ".claude" / "projects", place, ID).unlink()
    assert f"no conversation {ID}" in refused(place)


def test_cv_up_reads_only_a_transcript_that_is_a_plain_file(place):
    """A link in the transcript's place is not read, even when what it points at would pass."""
    path = transcript_files.transcript_path(_home() / ".claude" / "projects", place, ID)
    elsewhere = _home() / "elsewhere.jsonl"
    path.rename(elsewhere)
    path.symlink_to(elsewhere)
    live = []
    claude = Claude(live)
    assert f"no conversation {ID} was held in" in refused(place, claude=claude, live=live)
    assert claude.starts == []


def test_cv_up_resumes_only_a_conversation_that_was_held_in_the_role_s_folder(place):
    converse(place, cwd=str(_home()))
    assert f"no conversation {ID}" in refused(place)


def test_cv_up_never_starts_a_role_whose_conversation_or_name_is_running(place):
    live = [{"sessionId": ID, "name": "renamed", "cwd": place}]
    claude = Claude(live)
    assert "claude attach builder" in refused(place, claude=claude, live=live)
    assert claude.starts == []


def test_a_resume_at_the_worker_cap_is_refused_and_wakes_nothing(place):
    """A woken role takes memory like a started one, so cv up passes the cap as start_role does."""
    live = []
    claude = Claude(live)
    seen = []

    def full(record):
        seen.append(record.name)
        return "2 Claude Code sessions run, and the cap is 2. Stop one first: b7, b8"

    assert "the cap is 2" in refused(place, claude=claude, live=live, cap=full)
    assert claude.starts == [] and seen == ["builder"]


def test_a_machine_that_cannot_count_its_sessions_wakes_nothing(place):
    live = []
    claude = Claude(live)
    uncounted = role_up.Machine(
        home=_home(),
        table={"builder": {"folder": place}},
        host=ReadyHost(),
        cli=CLI,
        live=lambda: live,
        run=claude,
        projects=_home() / ".claude" / "projects",
    )
    with pytest.raises(role_up.Refused, match="no way to count the running sessions"):
        role_up.up("builder", uncounted)
    assert claude.starts == []


def test_cv_up_counts_every_claude_code_session_against_the_cap():
    record = role_up.Record("builder", ID, "/work")
    rows = [{"pid": 11, "name": "b7"}, {"pid": 12, "sessionId": "s12"}]
    assert "2 Claude Code sessions run, and the cap is 2. Stop one first: b7, s12" == cv.capped(
        2, lambda: [11, 12], lambda: rows
    )(record)
    assert cv.capped(3, lambda: [11, 12], lambda: rows)(record) is None
    assert cv.capped(None, lambda: [11, 12], lambda: rows)(record) is None


def test_cv_up_wakes_a_role_that_does_not_build_even_at_the_cap():
    rows = [{"pid": 11, "name": "b7"}, {"pid": 12, "sessionId": "s12"}]
    builds = lambda record: record.name.startswith("builder")  # noqa: E731
    at_cap = cv.capped(2, lambda: [11, 12], lambda: rows, builds=builds)
    assert at_cap(role_up.Record("manager", ID, "/work")) is None
    assert at_cap(role_up.Record("builder", ID, "/work")) is not None


def test_a_role_the_org_chart_cannot_place_counts_as_a_builder_at_cv_up(tmp_path):
    assert cv.builds_in([tmp_path])(role_up.Record("manager", ID, str(tmp_path))) is True


MADE_UP_ORG = """
[programme]
code = "acme"
name = "Acme Robots"

[components.arm]
name = "Robot arm"
folders = ["."]

[roles.manager]
name = "Manager"
sessions = ["acme-manager"]

[roles.builder]
component = "arm"
name = "Builder"
sessions = ["acme-builder"]
builder = true
"""


def test_cv_up_wakes_a_role_that_does_not_build_even_at_the_cap_by_a_real_org_file(tmp_path):
    repo = tmp_path / "acme"
    (repo / ".claude").mkdir(parents=True)
    (repo / ".claude" / "org.toml").write_text(MADE_UP_ORG, encoding="utf-8", newline="")
    rows = [{"pid": 11, "name": "b7"}, {"pid": 12, "sessionId": "s12"}]
    at_cap = cv.capped(2, lambda: [11, 12], lambda: rows, builds=cv.builds_in([repo]))
    assert at_cap(role_up.Record("acme-manager", ID, str(repo))) is None
    assert at_cap(role_up.Record("acme-builder", ID, str(repo))) is not None


def test_a_role_whose_name_claude_code_lists_as_running_is_not_started_again(place):
    live = []
    claude = Claude(live, agents=json.dumps([{"sessionId": OTHER, "name": "builder", "kind": "background"}]))
    assert "is running" in refused(place, claude=claude, live=live)
    assert claude.starts == []


def test_an_unnamed_session_claude_code_lists_blocks_only_by_its_conversation(place):
    live = []
    claude = Claude(live, agents=json.dumps([{"sessionId": OTHER, "kind": "background"}]))
    assert role_up.up("builder", machine(place, claude=claude, live=live))[0].startswith("builder is back")
    live.clear()
    claude = Claude(live, agents=json.dumps([{"sessionId": ID, "kind": "background"}]))
    assert "is running" in refused(place, claude=claude, live=live)
    assert claude.starts == []


@pytest.mark.parametrize(
    "agents",
    [
        None,  # claude agents exited non-zero
        subprocess.TimeoutExpired("claude", 15),
        FileNotFoundError("claude"),
        "",  # no output at all
        "not json",
        "{}",  # not a list
        json.dumps([{"name": "x"}]),  # an entry without a sessionId
        json.dumps(["x"]),
    ],
)
def test_cv_up_refuses_when_claude_code_s_session_list_cannot_be_read(place, agents):
    live = []
    claude = Claude(live, agents=agents)
    assert "cannot tell whether the role is running" in refused(place, claude=claude, live=live)
    assert claude.starts == []


@pytest.mark.parametrize(
    "kept",
    [
        "[]",  # a role the bridge started in a terminal window: Claude Code keeps no background session
        json.dumps([{"sessionId": ID, "kind": "background", "state": "stopped"}]),  # kept, with no name saved
        json.dumps([{"sessionId": ID, "name": "other", "kind": "background"}]),
        json.dumps([{"sessionId": ID, "name": "builder", "kind": "interactive"}]),
        json.dumps([{"sessionId": OTHER, "name": "builder", "kind": "background"}]),
        "not json",
    ],
)
def test_cv_up_wakes_only_a_conversation_claude_code_keeps_as_a_background_session_of_the_role_s_name(place, kept):
    """Seen with 2.1.335: a conversation that never ran in the background wakes with none of the
    settings it was started with."""
    live = []
    claude = Claude(live, kept=kept)
    assert "start_role" in refused(place, claude=claude, live=live)
    assert claude.starts == []


def test_a_copy_of_the_conversation_is_never_reported_as_the_role_coming_back(place):
    live = []
    said = refused(place, claude=Claude(live, becomes=OTHER), live=live)
    assert "copy" in said and OTHER in said


def test_the_copy_is_named_by_the_short_id_claude_stop_takes(place):
    """`claude stop` takes Claude Code's short id, not the conversation id (seen with 2.1.335)."""
    live = []
    claude = Claude(live, becomes=OTHER)
    said = refused(place, claude=claude, live=live)
    assert said.endswith(f"claude stop {OTHER[:8]}")
    claude.agents = json.dumps([{"sessionId": OTHER, "name": "builder", "id": "b9x"}])
    assert role_up.stop_id(OTHER, machine(place, claude=claude)) == "b9x"


def test_a_start_not_yet_seen_running_says_how_to_look(place):
    live = []
    out = role_up.up("builder", machine(place, claude=Claude(live, becomes=None), live=live))
    assert out == ["builder was started, but is not yet seen running. Look with: cv peek builder"]


def test_a_start_claude_code_refuses_says_what_it_said(place):
    kept = Claude([]).kept

    def failing(argv, cwd, timeout):
        if "agents" in argv:
            return 0, kept if "--all" in argv else "[]", ""
        return 1, "", "no such session\n"

    assert "no such session" in refused(place, claude=failing)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no flock; there cv up takes no lock")
def test_two_cv_ups_of_one_role_never_both_start_it(place):
    from claude_voice import uvlock

    live = []
    claude = Claude(live)
    with uvlock.held(_lock(_home(), "builder"), 0):
        said = refused(place, claude=claude, live=live)
    assert "another start of builder" in said and claude.starts == []


HOLDER = """
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
print("held", flush=True)
sys.stdin.read()
"""


def _lock(home, role):
    return home / ".local/state/claude-voice/locks" / f"start-{role}.lock"


def _held_elsewhere(home, role):
    """A real second process holding the role's start lock, as a cv up or a bridge would."""
    lock = _lock(home, role)
    lock.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(  # noqa: S603 - a list, never a shell
        [sys.executable, "-I", "-c", HOLDER, str(lock)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout.readline().strip() == "held"
    return holder


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no flock; there no start takes a lock")
def test_cv_up_and_start_role_share_the_role_s_one_start_lock(place):
    live = []
    claude = Claude(live)
    holder = _held_elsewhere(_home(), "builder")
    try:
        said = refused(place, claude=claude, live=live)
    finally:
        holder.communicate("")
    assert "another start of builder" in said and claude.starts == []


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no flock; there no start takes a lock")
async def test_start_role_holds_the_role_s_start_lock_from_the_name_check_through_the_record_write(
    tmp_path,
    world,  # noqa: F811
):
    ready_clone(world)
    starter = Starter(world[2])
    holder = _held_elsewhere(Path.home(), "contribute")
    try:
        async with Client(bridge(tmp_path, world, starter)) as c:
            out = await c.call_tool("start_role", {"role": "contribute"})
    finally:
        holder.communicate("")
    assert out.is_error and "another start of contribute" in out.content[0].text
    assert starter.calls == [] and Store(tmp_path / "b.db").get_setting("role:contribute") is None


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no flock; there no start takes a lock")
def test_the_role_s_start_lock_is_never_opened_through_a_link(place):
    lock = _lock(_home(), "builder")
    lock.parent.mkdir(parents=True, exist_ok=True)
    elsewhere = _home() / "elsewhere.lock"
    elsewhere.write_text("", encoding="utf-8", newline="")
    lock.symlink_to(elsewhere)
    said = refused(place)
    assert "start lock of builder could not be taken" in said


def test_cv_up_prints_the_outcome_and_says_why_when_it_refuses(place, capsys):
    live = []
    home = _home()
    assert cv.main(["up", "builder"], env={"HOME": str(home)}, make=lambda h: machine(place, live=live)) == 0
    assert "builder is back" in capsys.readouterr().out
    assert cv.main(["up", "builder"], env={"HOME": str(home)}, make=lambda h: machine(place, live=live)) == 1
    assert capsys.readouterr().err.startswith("cv: builder is running.")
