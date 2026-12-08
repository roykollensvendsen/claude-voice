"""`cv up --all`: every lost session back after a crash, in one command (#627).

Only a row the bridge itself checked is brought back, in its own folder, on the owner's model,
under its own name, with no permission mode given. Each one not brought back is named once,
with one short reason.
"""

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from claude_voice import role_up, roster, transcript_files

MODEL = "claude-opus-5-5"
IDS = {
    "shop": "11111111-1111-4111-8111-111111111111",
    "store": "22222222-2222-4222-8222-222222222222",
    "boss": "33333333-3333-4333-8333-333333333333",
    "gone": "44444444-4444-4444-8444-444444444444",
}


def row(tmp_path, name, state="lost", checked="yes", seen="2026-12-06T10:00+00:00", folder=None):
    place = folder or str((tmp_path / "repo").resolve())
    return roster.Row(
        "acme", name, place, IDS.get(name, IDS["gone"]), "", seen, state=state, kind="tmux", checked=checked
    )


def transcript(projects, r):
    path = transcript_files.transcript_path(projects, r.folder, r.conversation)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cwd": r.folder, "type": "user"}) + "\n", encoding="utf-8", newline="")


class Machine:
    """A stand-in computer: tmux sessions start at once and come back with their name."""

    def __init__(self, tmp_path, rows=(), cap=None, taken=(), screen="❯ ", agents=(), records=()):
        (tmp_path / "repo").mkdir(exist_ok=True)
        self.records = list(records)
        self.projects = tmp_path / "projects"
        self.ran, self.running, self.taken = [], [], set(taken)
        self.cap_after, self.screen, self.agents_list = cap, screen, list(agents)
        for r in rows:
            transcript(self.projects, r)

    def run(self, argv):
        self.ran.append(argv)
        if argv[1] == "has-session":
            return (0 if argv[-1].lstrip("=") in self.taken else 1), ""
        if argv[1] == "capture-pane":
            return 0, self.screen
        name, conversation = argv[argv.index("-s") + 1], argv[argv.index("--resume") + 1]
        self.running.append({"name": name, "sessionId": conversation, "kind": "interactive"})
        return 0, ""

    def cap(self):
        started = sum(1 for argv in self.ran if argv[1] == "new-session")
        return "the worker cap is reached" if self.cap_after is not None and started >= self.cap_after else None

    def box(self, **more):
        return role_up.Box(
            cli="/opt/claude",
            model=more.pop("model", MODEL),
            skip=more.pop("skip", ()),
            projects=self.projects,
            live=lambda: list(self.running),
            agents=lambda: list(self.agents_list),
            run=self.run,
            cap=self.cap,
            manager=more.pop("manager", lambda r: r.role == "boss"),
            records=lambda: list(self.records),
            sleep=lambda s: None,
            clock=iter(range(1000)).__next__,
        )

    def started(self):
        return [argv for argv in self.ran if argv[1] == "new-session"]


def test_a_crash_brings_every_lost_tmux_session_back_and_leaves_one_ended_on_purpose(tmp_path):
    rows = [row(tmp_path, "shop"), row(tmp_path, "store"), row(tmp_path, "boss"), row(tmp_path, "gone", state="ended")]
    machine = Machine(tmp_path, rows)
    said = role_up.up_all(rows, machine.box())
    assert sorted(argv[argv.index("-s") + 1] for argv in machine.started()) == ["boss", "shop", "store"]
    assert said == "3 sessions back."


def test_the_restore_command_is_a_list_with_the_name_folder_conversation_and_owner_model(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r])
    role_up.up_all([r], machine.box())
    assert machine.started() == [
        ["tmux", "new-session", "-d", "-s", "shop", "-c", r.folder, "--"]
        + ["/opt/claude", "--resume", r.conversation, "-n", "shop", "--model", MODEL]
    ]


def test_the_restore_command_never_holds_a_permission_mode_flag(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r])
    role_up.up_all([r], machine.box())
    assert not any(a.startswith("--permission-mode") or a.startswith("--dangerously") for a in machine.started()[0])


def test_no_session_is_restored_when_no_model_is_set(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r])
    assert role_up.up_all([r], machine.box(model=None)) == "0 sessions back. 1 not: shop (no model is set)."
    assert machine.started() == []


def test_a_row_the_bridge_did_not_check_is_not_restored(tmp_path):
    r = replace(row(tmp_path, "shop", checked=""), why="its program is not Claude Code")
    machine = Machine(tmp_path, [r])
    said = role_up.up_all([r], machine.box())
    assert said == "0 sessions back. 1 not: shop (not checked: its program is not Claude Code)."
    assert machine.started() == []


def test_a_skipped_name_is_not_restored_on_the_tmux_path(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r])
    assert "shop (the owner skips it)" in role_up.up_all([r], machine.box(skip=("shop",)))
    assert machine.started() == []


@pytest.mark.parametrize("name", ["lane:c", "lane.c", "-x", "a b", ""])
def test_a_name_with_a_colon_or_dot_is_refused(tmp_path, name):
    r = row(tmp_path, name)
    machine = Machine(tmp_path, [r])
    assert "tmux cannot take its name" in role_up.up_all([r], machine.box())
    assert machine.started() == []


def test_a_session_whose_conversation_is_gone_is_not_restored(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [])
    assert "shop (its conversation is gone)" in role_up.up_all([r], machine.box())
    assert machine.started() == []


def test_a_session_already_running_is_not_started_again(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r], agents=[{"sessionId": r.conversation, "name": "shop"}])
    assert "shop (it is already running)" in role_up.up_all([r], machine.box())
    assert machine.started() == []


def test_when_claude_code_cannot_list_its_sessions_nothing_starts(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r])
    box = replace(machine.box(), agents=lambda: None)
    assert "shop (cannot tell whether it runs)" in role_up.up_all([r], box)
    assert machine.started() == []


def test_a_taken_tmux_name_starts_nothing(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r], taken={"shop"})
    assert "shop (the name is taken in tmux)" in role_up.up_all([r], machine.box())
    assert machine.started() == []


def test_the_worker_cap_holds_back_the_rest_and_says_so(tmp_path):
    rows = [row(tmp_path, "shop"), row(tmp_path, "store")]
    machine = Machine(tmp_path, rows, cap=1)
    said = role_up.up_all(rows, machine.box(manager=lambda r: False))
    assert said == "1 session back. 1 not: store (the worker cap is reached)."


def test_the_restore_order_is_managers_then_oldest(tmp_path):
    rows = [
        row(tmp_path, "shop", seen="2026-12-06T10:00+00:00"),
        row(tmp_path, "store", seen="2026-12-06T09:00+00:00"),
        row(tmp_path, "boss", seen="2026-12-06T11:00+00:00"),
    ]
    assert [r.role for r in role_up.order(rows, lambda r: r.role == "boss")] == ["boss", "store", "shop"]


def test_a_resumed_session_on_a_trust_screen_is_reported_as_waiting(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r], screen="Do you trust the files in this folder?\n❯ 1. Yes, proceed")
    said = role_up.up_all([r], machine.box())
    assert said == "0 sessions back. 1 not: shop (waiting on a screen; look with cv peek shop)."


def test_a_session_that_never_shows_as_running_is_not_reported_back(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r])
    box = replace(machine.box(), live=lambda: [])
    assert "shop (started, but not seen running; look with cv peek shop)" in role_up.up_all([r], box)


def test_nothing_lost_says_so(tmp_path):
    machine = Machine(tmp_path)
    assert role_up.up_all([row(tmp_path, "shop", state="ended")], machine.box()) == "No session was lost."


def test_the_report_is_one_line_naming_each_session_not_brought_back(tmp_path):
    rows = [row(tmp_path, "shop"), row(tmp_path, "store", checked="")]
    machine = Machine(tmp_path, [rows[0]])
    said = role_up.up_all(rows, machine.box(skip=("shop",)))
    assert "\n" not in said
    assert said.startswith("0 sessions back. 2 not: ") and "shop (" in said and "store (" in said


def test_the_settings_take_a_skip_list_and_the_home_switch(tmp_path):
    from claude_voice import config

    f = tmp_path / "c.toml"
    f.write_text('[recovery]\nskip = ["old-lane"]\nhome = true\n', encoding="utf-8", newline="")
    loaded = config.load(f, env={"HOME": str(tmp_path)}).recovery
    assert (loaded.skip, loaded.home) == (("old-lane",), True)
    assert config.load(None, env={"HOME": str(tmp_path)}).recovery == config.Recovery((), False)


def test_a_recovery_skip_list_that_is_not_a_list_of_names_is_refused(tmp_path):
    from claude_voice import config

    f = tmp_path / "c.toml"
    f.write_text('[recovery]\nskip = "old-lane"\n', encoding="utf-8", newline="")
    with pytest.raises(config.ConfigError, match="skip"):
        config.load(f, env={"HOME": str(tmp_path)})


def test_cv_up_all_reads_the_sessions_file_and_prints_one_line(tmp_path, capsys):
    from claude_voice import cv

    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r])
    roster.write(tmp_path / roster.FILE.relative_to("~"), [r])
    code = cv.main(["up", "--all"], env={"HOME": str(tmp_path)}, make_all=lambda home: machine.box())
    assert (code, capsys.readouterr().out) == (0, "1 session back.\n")


@pytest.mark.parametrize("argv", [["up"], ["up", "builder", "--all"]])
def test_cv_up_takes_a_role_or_all_never_both(tmp_path, argv):
    from claude_voice import cv

    with pytest.raises(SystemExit):
        cv.main(
            argv,
            env={"HOME": str(tmp_path)},
            make=lambda home: pytest.fail("nothing may start"),
            make_all=lambda home: pytest.fail("nothing may start"),
        )


SETTINGS = json.dumps({"permissions": {"deny": ["Bash(git push:*)"]}})


def started_with(r, settings=SETTINGS, **more):
    """The bridge's record of starting the row's role with `settings`, as launch_role writes it."""
    sha = hashlib.sha256(settings.encode("utf-8")).hexdigest()
    return {"name": r.role, "id": r.conversation, "settings_sha256": sha, "settings": settings, **more}


def test_a_role_comes_back_with_the_exact_settings_it_was_started_with(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r], records=[started_with(r)])
    assert role_up.up_all([r], machine.box()) == "1 session back."
    assert machine.started()[0][-2:] == ["--settings", SETTINGS]


def test_a_role_recorded_with_settings_never_comes_back_without_them(tmp_path):
    """A record from before the settings were kept has a fingerprint but no settings."""
    r = row(tmp_path, "shop")
    held = started_with(r)
    del held["settings"]
    machine = Machine(tmp_path, [r], records=[held])
    said = role_up.up_all([r], machine.box())
    assert said == "0 sessions back. 1 not: shop (its record keeps no settings; start it again with start_role)."
    assert machine.started() == []


def test_a_resume_passes_settings_only_when_they_match_the_recorded_fingerprint(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r], records=[started_with(r, settings_sha256="0" * 64)])
    said = role_up.up_all([r], machine.box())
    assert said == "0 sessions back. 1 not: shop (its settings changed; start it again with start_role)."
    assert machine.started() == []


def test_a_row_the_bridge_did_not_start_as_a_role_comes_back_with_no_settings(tmp_path):
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r], records=[started_with(row(tmp_path, "store"))])
    assert role_up.up_all([r], machine.box()) == "1 session back."
    assert "--settings" not in machine.started()[0]


def test_a_row_named_like_a_role_but_on_another_conversation_is_not_resumed(tmp_path):
    """The role was started again since; its old conversation would come back without its settings."""
    r = row(tmp_path, "shop")
    machine = Machine(tmp_path, [r], records=[started_with(r, id=IDS["gone"])])
    said = role_up.up_all([r], machine.box())
    assert "shop (its record is for another conversation; start it again with start_role)" in said
    assert machine.started() == []


def test_the_records_cv_up_all_reads_are_the_bridge_s_role_records(tmp_path):
    from claude_voice.store import Store

    store = Store(tmp_path / "bridge.db")
    store.set_setting("role:shop", {"name": "shop", "id": IDS["shop"]})
    store.set_setting("role:other", "not a record")
    found = role_up.role_records(role_up._Settings(tmp_path / "bridge.db"), {"shop": {}, "other": {}, "none": {}})
    assert found == [{"name": "shop", "id": IDS["shop"]}]


def test_the_folder_comes_from_the_row_and_must_still_be_there(tmp_path):
    r = row(tmp_path, "shop", folder=str(tmp_path / "moved"))
    machine = Machine(tmp_path, [])
    assert "shop (its conversation is gone)" in role_up.up_all([r], machine.box())
    assert not Path(r.folder).exists() and machine.started() == []
