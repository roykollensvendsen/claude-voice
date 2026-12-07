"""The box log's smaller edges: where a session's project ends, which hook a folder names, and
rules or log lines that cannot be read."""

import json

import pytest

from claude_voice import boxes
from claude_voice.boxes import Box, Rules, Triager

SESSION_HOOK = "python3 -I /x/hook_entry.py session --repos a/b"


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


def test_a_folder_under_home_with_no_project_above_it_has_no_project(home):
    """The walk up stops at home: home's own settings are the owner's, not a project's."""
    (home / ".claude").mkdir()
    assert boxes.project_root(str(home / "notes" / "today"), home) is None


def test_the_session_hook_is_the_one_whole_command_the_bridge_writes(home):
    """Entries that are not tables, hooks that are not tables and other hooks are passed over."""
    repo = home / "repo"
    (repo / ".claude").mkdir(parents=True)
    pre_tool_use = [
        "not a table",
        {"matcher": "Bash", "hooks": ["not a table", {"type": "command", "command": "python3 -I /x/phone_hook.py"}]},
        {"matcher": "Bash", "hooks": [{"type": "command", "command": SESSION_HOOK}]},
    ]
    settings = {"hooks": {"PreToolUse": pre_tool_use}}
    (repo / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    assert boxes.rules_for(str(repo), home).hook == SESSION_HOOK


def test_a_folder_that_names_no_session_hook_has_none(home):
    repo = home / "repo"
    (repo / ".claude").mkdir(parents=True)
    hooks = [{"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -I /x/phone_hook.py"}]}]
    (repo / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": hooks}}), encoding="utf-8")
    assert boxes.rules_for(str(repo), home).hook is None


def test_a_file_rule_never_covers_a_call_that_names_no_file(home):
    """A read with no path is no read of the folder a rule names."""
    box = Box("Read", {}, str(home), "auto")
    assert not boxes.matches("Read(//**)", box, home)


@pytest.mark.parametrize("rule", ["Bash(git push", "two words", "Bash(x) extra", ""])
def test_a_rule_that_cannot_be_read_covers_nothing(rule, home):
    assert not boxes.matches(rule, Box("Bash", {"command": "git push"}, str(home), "auto"), home)


def test_a_session_hook_command_that_cannot_be_split_never_asks(home):
    """An unclosed quote in the hook's command is no ask: the box is put down to no rule at all."""
    rules = Rules(hook="python3 -I '/x/hook_entry.py session")
    box = Box("Bash", {"command": "rm -rf build"}, str(home), "auto")
    assert boxes.cause(box, rules, home) == boxes.NO_RULE


def test_a_log_line_that_is_not_json_is_passed_over(tmp_path):
    """One torn or hand-edited line never hides the causes of the boxes around it."""
    log = tmp_path / "boxes.jsonl"
    lines = [
        json.dumps({"prompt": "p1", "cause": "ask rule: Bash(gh pr comment *)"}),
        "{ torn",
        json.dumps(["not", "a", "table"]),
        json.dumps({"prompt": 7, "cause": "a number is no prompt id"}),
        json.dumps({"prompt": "p2", "cause": "no rule"}),
    ]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert Triager(file=log, home=tmp_path).causes() == {"p1": "ask rule: Bash(gh pr comment *)", "p2": "no rule"}
