"""A command the push guard refuses because it failed leaves one line in the box log, the same
line the session hook writes, so the doctor counts the two together."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest
from crash_guard import crash_refused

from claude_voice import boxes, crash_line, doctor, guard

UPSTREAM = "acme/bridge"
SECRET = "hunter2-not-in-the-log"


def _boom(*args, **kwargs):
    raise RuntimeError("boom")


def _hook_input(tmp_path: Path) -> dict:
    command = f"git push https://user:{SECRET}@example.invalid/x main"
    return {"tool_name": "Bash", "session_id": "s1", "cwd": str(tmp_path), "tool_input": {"command": command}}


def _lines(home: Path) -> list[dict]:
    log = home / ".local" / "state" / "claude-voice" / "boxes.jsonl"
    return [json.loads(raw) for raw in log.read_text(encoding="utf-8").splitlines()]


@pytest.mark.crash_path
def test_a_push_guard_crash_refusal_leaves_a_line_in_the_box_log(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # where Windows looks for `~`
    monkeypatch.setattr(guard, "decide", _boom)
    crash_refused(guard.answer(_hook_input(tmp_path), UPSTREAM)["hookSpecificOutput"], "RuntimeError")
    [line] = _lines(tmp_path)
    assert line["cause"] == "hook-crash" and line["kind"] == "RuntimeError"
    assert line["session"] == "s1" and line["tool"] == "Bash" and line["hook"] == "push guard"
    assert SECRET not in json.dumps(line) and "git push" not in json.dumps(line)


@pytest.mark.crash_path
def test_a_guard_crash_outside_its_judges_leaves_a_line_too(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # where Windows looks for `~`
    monkeypatch.setattr(guard, "answer", _boom)
    monkeypatch.setattr(sys, "argv", ["guard", "--upstream", UPSTREAM])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(_hook_input(tmp_path))))
    assert guard.main() == 0
    crash_refused(json.loads(capsys.readouterr().out)["hookSpecificOutput"], "RuntimeError")
    [line] = _lines(tmp_path)
    assert line["cause"] == "hook-crash" and line["session"] == "s1"


@pytest.mark.crash_path
def test_a_guard_crash_line_that_cannot_be_written_never_undoes_the_refusal(tmp_path, monkeypatch):
    """Neither a log folder that cannot be written nor a writer that cannot be loaded, missing or
    broken, undoes the refusal; each costs only the line."""
    home = tmp_path / "home-is-a-file"
    home.write_text("", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(guard, "decide", _boom)
    crash_refused(guard.answer(_hook_input(tmp_path), UPSTREAM)["hookSpecificOutput"], "RuntimeError")

    def broken(name):
        raise FileNotFoundError(f"{name}.py")

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(guard, "_beside", broken)
    crash_refused(guard.answer(_hook_input(tmp_path), UPSTREAM)["hookSpecificOutput"], "RuntimeError")
    assert not (tmp_path / ".local").exists()


@pytest.mark.crash_path
def test_a_hook_crash_line_with_no_home_folder_is_skipped(no_home_folder, tmp_path, monkeypatch):
    """Both hooks that write through crash_line: the refusal stands, and no folder named ~ appears."""
    from claude_voice import session_hook

    monkeypatch.setattr(guard, "decide", _boom)
    said = guard.answer(_hook_input(tmp_path), UPSTREAM)["hookSpecificOutput"]
    crash_refused(said, "RuntimeError")
    assert said["permissionDecisionReason"] == guard.CRASH_REFUSED.format(kind="RuntimeError")
    monkeypatch.setattr(session_hook, "decision", _boom)
    call = {"tool_name": "Bash", "session_id": "s1", "cwd": str(tmp_path), "tool_input": {"command": "ls"}}
    said = session_hook.answer(call, tmp_root=tmp_path, repos=[], terms=None)["hookSpecificOutput"]
    crash_refused(said, "RuntimeError")
    assert said["permissionDecisionReason"] == session_hook.CRASH_REFUSED.format(kind="RuntimeError")
    assert not (tmp_path / "~").exists()


@pytest.mark.crash_path
@pytest.mark.skipif(sys.platform == "win32", reason="links need rights Windows test runners lack")
def test_a_hook_crash_line_never_follows_a_link(linked_box_log, tmp_path, monkeypatch):
    """Both hooks that write through crash_line: the refusal stands, and the linked file stays empty."""
    from claude_voice import session_hook

    monkeypatch.setattr(guard, "decide", _boom)
    said = guard.answer(_hook_input(tmp_path), UPSTREAM)["hookSpecificOutput"]
    crash_refused(said, "RuntimeError")
    assert said["permissionDecisionReason"] == guard.CRASH_REFUSED.format(kind="RuntimeError")
    monkeypatch.setattr(session_hook, "decision", _boom)
    call = {"tool_name": "Bash", "session_id": "s1", "cwd": str(tmp_path), "tool_input": {"command": "ls"}}
    said = session_hook.answer(call, tmp_root=tmp_path, repos=[], terms=None)["hookSpecificOutput"]
    crash_refused(said, "RuntimeError")
    assert said["permissionDecisionReason"] == session_hook.CRASH_REFUSED.format(kind="RuntimeError")
    assert linked_box_log.read_text(encoding="utf-8") == ""


def test_the_guard_writes_the_line_the_session_hook_writes_to_the_log_the_bridge_reads():
    assert Path(crash_line.BOX_LOG) == boxes.LOG
    assert not hasattr(guard, "BOX_LOG") and not hasattr(guard, "CRASH_CAUSE")  # the one writer holds both


@pytest.mark.crash_path
def test_the_doctor_counts_push_guard_crashes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # where Windows looks for `~`
    monkeypatch.setattr(guard, "decide", _boom)
    for _ in range(doctor.HOOK_CRASHES_FLAGGED):
        crash_refused(guard.answer(_hook_input(tmp_path), UPSTREAM)["hookSpecificOutput"], "RuntimeError")
    assert doctor.hook_crashes(tmp_path / ".local" / "state" / "claude-voice")["ok"] is False
