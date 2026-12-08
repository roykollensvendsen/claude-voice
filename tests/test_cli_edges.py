"""The command line's own decisions, each on its own: the board sync with no board or no
GitHub, claiming a review, how a plugin's state is said, and refusals. Every test runs with
stand-ins and a home folder of its own, so nothing reaches GitHub, a plugin or the owner's files."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from claude_voice import cli, plugins
from claude_voice.config import PluginSpec
from claude_voice.tracker import github

HEAD = "a" * 40


def test_the_board_sync_without_a_board_in_the_settings_syncs_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(github, "settings_from", lambda path: None)
    assert cli.tracker_command(False, {"HOME": str(tmp_path)}) == 0
    assert "nothing to sync" in capsys.readouterr().out


def test_the_board_sync_that_cannot_reach_github_says_it_tries_again(tmp_path, monkeypatch, capsys):
    def unreachable(*args, **kwargs):
        raise github.SyncError("timed out")

    monkeypatch.setattr(github, "settings_from", lambda path: object())
    monkeypatch.setattr(github, "sync", unreachable)
    assert cli.tracker_command(False, {"HOME": str(tmp_path)}, client=object()) == 1
    said = capsys.readouterr().err
    assert "timed out" in said and "tries again next run" in said


def test_the_board_sync_reads_the_settings_file_the_environment_names(tmp_path, monkeypatch):
    read = []
    monkeypatch.setattr(github, "settings_from", lambda path: read.append(path))
    cli.tracker_command(True, {"HOME": str(tmp_path), "CLAUDE_VOICE_CONFIG": "~/other.toml"})
    assert read == [tmp_path / "other.toml"]


@pytest.mark.parametrize(
    ("name", "by", "head"),
    [
        (None, "quality-2", HEAD),
        ("bridge-7.quality.json", None, HEAD),
        ("bridge-7.quality.json", "quality-2", None),
        ("bridge-7.quality.json", "quality-2", HEAD[:12]),
        ("bridge-7.architect.json", "quality-2", HEAD),
    ],
)
def test_a_claim_without_the_reviewers_own_file_name_and_full_head_is_refused(tmp_path, capsys, name, by, head):
    assert cli.claim_command(name, by, head, {"HOME": str(tmp_path)}) == 1
    assert "Refused" in capsys.readouterr().err


def _reviews(home):
    folder = home / ".local" / "state" / "claude-voice" / "reviews"
    folder.mkdir(parents=True)
    return folder


def test_a_claim_marks_the_review_as_started_and_keeps_its_notes(tmp_path, capsys):
    reviews = _reviews(tmp_path)
    (reviews / "bridge-7.quality.json").write_text(
        json.dumps({"by": "quality-2", "notes": "n"}), encoding="utf-8", newline=""
    )
    assert cli.claim_command("bridge-7.quality.json", "quality-2", HEAD, {"HOME": str(tmp_path)}) == 0
    body = json.loads((reviews / "bridge-7.quality.json").read_text(encoding="utf-8"))
    assert (body["verdict"], body["head"], body["notes"]) == ("reviewing", HEAD, "n")
    assert "claimed bridge-7.quality.json" in capsys.readouterr().out


def test_a_claim_of_a_head_already_approved_changes_nothing(tmp_path, capsys):
    reviews = _reviews(tmp_path)
    approved = json.dumps({"by": "quality-2", "verdict": "approve", "head": HEAD})
    (reviews / "bridge-7.quality.json").write_text(approved, encoding="utf-8", newline="")
    assert cli.claim_command("bridge-7.quality.json", "quality-2", HEAD, {"HOME": str(tmp_path)}) == 0
    assert (reviews / "bridge-7.quality.json").read_text(encoding="utf-8") == approved
    assert "nothing changed" in capsys.readouterr().out


def test_a_claim_on_another_reviewers_file_is_refused(tmp_path, capsys):
    reviews = _reviews(tmp_path)
    (reviews / "bridge-7.quality.json").write_text(
        json.dumps({"by": "quality-claude-voice"}), encoding="utf-8", newline=""
    )
    assert cli.claim_command("bridge-7.quality.json", "quality-2", HEAD, {"HOME": str(tmp_path)}) == 1
    assert "nothing was written" in capsys.readouterr().err


def test_repos_sync_is_not_built_yet(capsys):
    assert cli.repos_command(False, {}) == 2
    assert "repos sync" in capsys.readouterr().err


SPEC = PluginSpec(name="fuel", command="fuel-mcp", args=[], cwd="/x", tools=["fuel_price", "fuel_map"])


@pytest.mark.parametrize(
    ("why", "said"),
    [
        ("started", "approved"),
        ("not started: no such folder", "approved, but it was not started: no such folder"),
        ("not started", "approved, but it did not start; check its command and folder"),
    ],
)
def test_a_plugins_state_is_approved_only_when_a_restart_would_offer_it(monkeypatch, why, said):
    monkeypatch.setattr(plugins, "check_one", lambda spec: (None, None, why))
    assert cli._plugin_state(SPEC) == said


def test_a_plugin_not_approved_says_the_command_that_approves_it(monkeypatch):
    monkeypatch.setattr(plugins, "check_one", lambda spec: (None, None, "not approved"))
    said = cli._plugin_state(SPEC)
    assert said.startswith("not approved; to approve it, run: ") and said.endswith(" plugins approve fuel")


def test_a_settings_file_without_plugins_says_so(capsys):
    assert cli._list_plugins([]) == 0
    assert capsys.readouterr().out == "No plugins in the settings file.\n"


def test_the_owner_sees_each_approved_tool_its_inputs_and_what_the_voice_reads(capsys):
    listing = {
        "fuel_price": {
            "schema": {"type": "object", "properties": {"place": {"type": "string"}}},
            "read_only": True,
            "description": "Fuel prices near a place.",
        }
    }
    cli._show_approved(SPEC, listing)
    out = capsys.readouterr().out
    assert "fuel_map: not in it" in out
    assert "fuel_price takes: " in out and "says it only reads" in out
    assert "the voice reads: Fuel prices near a place." in out


def _settings(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8", newline="")
    return {"HOME": str(tmp_path), "CLAUDE_VOICE_CONFIG": str(path)}


def test_a_settings_file_without_machines_says_so(tmp_path, capsys):
    assert cli.machines_command("list", None, _settings(tmp_path, "")) == 0
    assert capsys.readouterr().out == "No machines in the settings file.\n"


def test_pairing_a_machine_not_in_the_settings_is_refused(tmp_path, capsys):
    assert cli.machines_command("approve", "laptop", _settings(tmp_path, "")) == 1
    assert "no machine 'laptop'" in capsys.readouterr().err


def test_approving_a_plugin_not_in_the_settings_is_refused(tmp_path, capsys):
    assert cli.plugins_command("approve", "fuel", _settings(tmp_path, "")) == 1
    assert "no plugin 'fuel'" in capsys.readouterr().err


def test_settings_that_cannot_be_read_leave_no_machines_and_name_the_fix(tmp_path, capsys):
    env = _settings(tmp_path, "this is = = not toml")
    assert cli._machine_names(env) == []
    said = capsys.readouterr().err
    assert env["CLAUDE_VOICE_CONFIG"] in said and "claude-voice permissions" in said


def test_a_listing_of_machines_from_settings_that_are_not_toml_fails_in_one_line(tmp_path, capsys):
    assert cli.machines_command("list", None, _settings(tmp_path, "this is = = not toml")) == 1
    said = capsys.readouterr().err
    assert said.startswith("claude-voice: ") and said.count("\n") == 1


def test_settings_that_cannot_be_read_stop_the_bridge_in_one_line_before_it_starts(tmp_path, capsys):
    started = []
    env = {**_settings(tmp_path, "this is = = not toml"), "CLAUDE_VOICE_ROOT": str(tmp_path)}
    assert cli.main(["serve", "--transport", "stdio"], env=env, serve=started.append) == 1
    said = capsys.readouterr().err
    assert started == []
    assert said.startswith("claude-voice: ") and said.count("\n") == 1 and "fix the TOML" in said


def test_the_folders_named_are_the_clones_used(tmp_path):
    assert cli._the_clones([tmp_path], {}) == [tmp_path]


def test_a_clone_with_no_session_hook_written_is_named_with_the_fix(tmp_path, capsys):
    clone = tmp_path / "clone"
    clone.mkdir()
    assert cli.hook_check_command([clone], {"HOME": str(tmp_path)}) == 1
    out = capsys.readouterr().out
    assert "no session hook is written" in out and "claude-voice permissions" in out


@pytest.mark.parametrize(
    ("name", "values", "from_manifest"),
    [(None, [], True), ("fuel", ["fuel_price"], True), ("fuel", [], False)],
)
def test_plugin_tools_are_taken_only_from_the_plugins_own_manifest(capsys, name, values, from_manifest):
    options = SimpleNamespace(values=values, from_manifest=from_manifest)
    assert cli._tools_command(name, options, {}) == 1
    assert "--from-manifest" in capsys.readouterr().err
