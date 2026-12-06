"""The floor every OpenCode session the bridge starts runs under (harness layer v1.2, k1).

The bridge writes it into its own private state folder, one file per session, so the session
can neither write it nor read another session's. It asks before shell and edits, refuses
folders outside the session's own, and refuses the owner's private folders by name.
"""

import json
import os
import stat
import sys

import pytest

from claude_voice import opencode_floor

HOME = opencode_floor.Path("/home/someone")


def denied(config, tool):
    return {pattern for pattern, action in config["permission"][tool].items() if action == "deny"}


def test_shell_and_edits_ask_and_folders_outside_are_refused():
    permission = opencode_floor.floor(HOME)["permission"]
    assert permission["bash"] == "ask"
    assert permission["edit"]["*"] == "ask"
    assert permission["external_directory"] == "deny"


@pytest.mark.parametrize(
    "folder",
    [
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
    ],
)
def test_every_folder_that_runs_as_the_owner_is_refused_to_reads_and_edits(folder):
    config = opencode_floor.floor(HOME)
    for tool in ("read", "edit"):
        assert f"{HOME}/{folder}" in denied(config, tool)
        assert f"{HOME}/{folder}/**" in denied(config, tool)


def test_a_refusal_comes_after_the_general_rule_so_it_wins():
    """OpenCode takes the last rule that matches, so the catch-all must come first."""
    for tool in ("read", "edit"):
        rules = list(opencode_floor.floor(HOME)["permission"][tool])
        assert rules[0] == "*"


def test_reads_inside_the_sessions_own_folder_are_allowed():
    assert opencode_floor.floor(HOME)["permission"]["read"]["*"] == "allow"


def test_the_floor_is_written_in_the_bridges_private_folder_one_file_per_session(tmp_path):
    state = tmp_path / "state"
    path = opencode_floor.write(state, "ses_abc123", HOME)
    assert path.parent == state / "opencode"
    assert json.loads(path.read_text(encoding="utf-8")) == opencode_floor.floor(HOME)
    if sys.platform != "win32":
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_writing_again_replaces_the_file_whole(tmp_path):
    first = opencode_floor.write(tmp_path, "ses_abc123", HOME)
    first.write_text("{ broken", encoding="utf-8")
    again = opencode_floor.write(tmp_path, "ses_abc123", HOME)
    assert again == first
    assert json.loads(again.read_text(encoding="utf-8")) == opencode_floor.floor(HOME)
    assert os.listdir(again.parent) == [again.name]


@pytest.mark.parametrize("session", ["", "../x", "a/b", "-s", ".hidden", "a" * 200, "x y"])
def test_a_session_id_that_could_name_another_file_is_refused(tmp_path, session):
    with pytest.raises(ValueError):
        opencode_floor.write(tmp_path, session, HOME)
    assert not (tmp_path / "opencode").exists() or os.listdir(tmp_path / "opencode") == []
