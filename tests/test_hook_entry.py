"""Both safety hooks start through one small file, so a hook whose own file is broken still
refuses every command, and leaves a line the doctor counts."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import claude_voice
from claude_voice import boxes, guard, hook_entry, permissions, roles, session_hook

SOURCE = Path(claude_voice.__file__).parent
#: What each hook needs beside the start file in a copy of the package.
FILES = {
    "session": ["hook_entry.py", "session_hook.py", "safe_git.py", "shell_text.py", "steering.py"],
    "guard": ["__init__.py", "hook_entry.py", "guard.py", "home_repo.py", "safe_git.py", "shell_text.py"],
}
ARGS = {"session": ["--repos", "acme/garage"], "guard": ["--upstream", "acme/garage"]}
SAMPLE = {"tool_name": "Bash", "session_id": "s1", "cwd": "/", "tool_input": {"command": "rm -r /nowhere"}}


def _copy(tmp_path: Path, hook: str, broken: str | None = None) -> Path:
    """A copy of the package with only what this hook needs, one file broken when named."""
    folder = tmp_path / "copy" / "claude_voice"
    folder.mkdir(parents=True)
    for name in FILES[hook]:
        shutil.copy(SOURCE / name, folder / name)
    if broken:
        (folder / broken).write_text("def broken(:\n", encoding="utf-8")
    return folder / "hook_entry.py"


def _run(entry: Path, hook: str, home: Path) -> tuple[subprocess.CompletedProcess[str], list[dict]]:
    """The start file run as Claude Code runs it, by its path and isolated, with its home here."""
    out = subprocess.run(
        [sys.executable, "-I", str(entry), hook, *ARGS[hook]],
        input=json.dumps(SAMPLE),
        capture_output=True,
        text=True,
        check=False,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        cwd=home,
    )
    log = home / ".local/state/claude-voice/boxes.jsonl"
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    return out, lines


@pytest.mark.parametrize(
    ("hook", "broken", "name"), [("session", "session_hook.py", "session hook"), ("guard", "guard.py", "push guard")]
)
def test_a_hook_that_cannot_be_loaded_refuses_every_command(tmp_path, hook, broken, name):
    """A copy of the package whose hook file has a syntax error, run as Claude Code runs it."""
    out, lines = _run(_copy(tmp_path, hook, broken), hook, tmp_path)
    assert out.returncode == 0, out.stderr
    said = json.loads(out.stdout)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny"
    assert f"the {name} could not start (SyntaxError)" in said["permissionDecisionReason"]
    assert "tell the manager" in said["permissionDecisionReason"]
    found = [(line["cause"], line["kind"], line["hook"], line["session"]) for line in lines]
    assert found == [("hook-crash", "SyntaxError", name, "s1")]
    assert "rm -r" not in json.dumps(lines)  # the line never carries the command


def test_a_session_hook_file_that_is_missing_refuses_every_command(tmp_path):
    entry = _copy(tmp_path, "session")
    (entry.parent / "session_hook.py").unlink()
    out, lines = _run(entry, "session", tmp_path)
    assert json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert lines[0]["kind"] == "FileNotFoundError"


def test_a_sound_session_hook_answers_through_the_start_file_as_it_did_alone(tmp_path):
    out, lines = _run(_copy(tmp_path, "session"), "session", tmp_path)
    assert json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert lines == []


def test_a_sound_guard_answers_through_the_start_file(tmp_path):
    out, lines = _run(_copy(tmp_path, "guard"), "guard", tmp_path)
    assert out.returncode == 0, out.stderr
    assert out.stdout == "" and lines == []  # no push, so the guard leaves the command alone


def test_an_unknown_hook_word_refuses(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(SAMPLE)))
    assert hook_entry.main(["sessoin"]) == 0
    said = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny" and "(UnknownHook)" in said["permissionDecisionReason"]


def test_a_hook_that_fails_after_loading_still_refuses(tmp_path, monkeypatch, capsys):
    def boom(argv):
        raise RuntimeError("boom")

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setitem(hook_entry.LOADERS, "session", lambda: boom)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(SAMPLE)))
    assert hook_entry.main(["session"]) == 0
    said = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny" and "(RuntimeError)" in said["permissionDecisionReason"]


def test_a_start_file_line_that_cannot_be_written_never_undoes_the_refusal(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.write_text("a file where the home folder should be", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setitem(hook_entry.LOADERS, "session", lambda: (_ for _ in ()).throw(SyntaxError("bad")))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(SAMPLE)))
    assert hook_entry.main(["session"]) == 0
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_the_start_file_writes_where_the_doctor_reads_and_counts():
    assert Path(hook_entry.BOX_LOG) == boxes.LOG == session_hook.BOX_LOG
    assert hook_entry.CRASH_CAUSE == session_hook.CRASH_CAUSE == guard.CRASH_CAUSE


def test_the_session_hook_is_started_through_the_start_file():
    command = permissions.hook_command(["acme/garage"], None)
    words = command.split()
    assert words[2] == str(Path(hook_entry.__file__).resolve()) and words[3] == "session"
    assert permissions.hook_repos(command) == ["acme/garage"]


def test_the_push_guard_is_started_through_the_start_file():
    command = roles._guard_command({}, "acme/garage", False, True)
    assert f"-I {Path(hook_entry.__file__).resolve()} guard --upstream acme/garage" in command


@pytest.mark.parametrize(
    "command",
    [
        "python3 -I /x/session_hook.py --repos a/b",
        "python3 -I /x/hook_entry.py session --repos a/b",
        "python3 -I '/x y/hook_entry.py' session --repos a/b",
    ],
)
def test_the_session_hook_is_known_in_its_old_and_its_new_form(command):
    assert hook_entry.is_session_hook(command)
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}}
    assert permissions.written_hook(settings) == command


@pytest.mark.parametrize("command", ["python3 -I /x/hook_entry.py guard --upstream a/b", "python3 -I /x/phone_hook.py"])
def test_another_hook_is_never_taken_for_the_session_hook(command):
    assert not hook_entry.is_session_hook(command)


def test_writing_the_hook_again_replaces_the_old_form_instead_of_adding_a_second(tmp_path):
    old = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -I /x/session_hook.py --repos a/b"}]}
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -I /x/phone_hook.py"}]}
    new = permissions.hook_command(["a/b"], None)
    hooks = permissions._with_hook({"hooks": {"PreToolUse": [old, other]}}, new)["hooks"]["PreToolUse"]
    commands = [h["command"] for entry in hooks for h in entry["hooks"]]
    assert commands == ["python3 -I /x/phone_hook.py", new]
