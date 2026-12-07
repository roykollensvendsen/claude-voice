"""A session hook that fails refuses the command; each such refusal leaves one line in the box
log, and the doctor flags the hook when it keeps failing. Every test uses a home of its own."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from claude_voice import boxes, crash_line, doctor, session_hook

# Every test here is of the hook failing, so each sees the real crash refusal.
pytestmark = pytest.mark.crash_path
CRASHED = "(RuntimeError)"
COMMAND = "rm -r build TOKEN=s3cret"
CALL = {"tool_name": "Bash", "session_id": "s1", "cwd": "/", "tool_input": {"command": COMMAND}}
NEXT_STEP = "the session hook is failing; check the bridge log and tell the manager"


def _failing(monkeypatch):
    def fails(*args, **kwargs):
        raise RuntimeError("a judge broke")

    monkeypatch.setattr(session_hook, "decision", fails)


def _answer():
    return session_hook.answer(CALL, tmp_root=session_hook.Path("/nowhere"), repos=[], terms=None)


def _lines(home):
    log = home / ".local" / "state" / "claude-voice" / "boxes.jsonl"
    return [json.loads(raw) for raw in log.read_text(encoding="utf-8").splitlines()]


def test_a_hook_crash_refusal_leaves_a_line_in_the_box_log(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # where Windows looks for `~`
    _failing(monkeypatch)
    said = _answer()["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny" and CRASHED in said["permissionDecisionReason"]
    [line] = _lines(tmp_path)
    assert (line["cause"], line["kind"], line["session"], line["tool"]) == ("hook-crash", "RuntimeError", "s1", "Bash")
    assert datetime.fromisoformat(line["at"]) > datetime.now(UTC) - timedelta(minutes=1)
    assert "s3cret" not in json.dumps(line) and "rm" not in json.dumps(line)


def test_a_crash_line_that_cannot_be_written_never_undoes_the_refusal(monkeypatch, tmp_path):
    """Neither a log folder that cannot be written nor a writer that cannot be loaded, missing or
    broken, undoes the refusal; each costs only the line."""
    blocked = tmp_path / "home"
    blocked.write_text("a file where the home folder should be", encoding="utf-8")
    monkeypatch.setenv("HOME", str(blocked))
    monkeypatch.setenv("USERPROFILE", str(blocked))
    _failing(monkeypatch)
    said = _answer()["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny" and CRASHED in said["permissionDecisionReason"]

    def broken(name):
        raise FileNotFoundError(f"{name}.py")

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(session_hook, "_beside", broken)
    said = _answer()["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny" and "(RuntimeError)" in said["permissionDecisionReason"]
    assert not (tmp_path / ".local").exists()


def test_the_hook_writes_the_box_log_the_bridge_reads():
    assert Path(crash_line.BOX_LOG) == boxes.LOG
    assert not hasattr(session_hook, "BOX_LOG")  # the one writer holds the name


def _log(path, *ages_and_causes):
    now = datetime.now(UTC)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [{"at": (now - age).isoformat(timespec="seconds"), "cause": cause} for age, cause in ages_and_causes]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines) + "not json\n", encoding="utf-8")
    return now


def test_only_hook_crashes_in_the_window_are_counted(tmp_path):
    log = tmp_path / "boxes.jsonl"
    minutes = timedelta(minutes=1)
    now = _log(
        log,
        (10 * minutes, "hook-crash"),
        (59 * minutes, "hook-crash"),
        (61 * minutes, "hook-crash"),
        (5 * minutes, boxes.NOT_AUTO),
    )
    assert boxes.crashes_since(log, now - timedelta(hours=1)) == 2
    assert boxes.crashes_since(tmp_path / "none.jsonl", now) == 0


def test_three_hook_crashes_in_an_hour_are_flagged_with_the_next_step(tmp_path):
    minute = timedelta(minutes=1)
    _log(tmp_path / "boxes.jsonl", *[(n * minute, "hook-crash") for n in (1, 20, 50)])
    found = doctor.hook_crashes(tmp_path)
    assert (found["id"], found["ok"], found["required"]) == ("hook_crashes", False, False)
    assert "3" in found["detail"] and found["fix"] == NEXT_STEP.capitalize()


def test_two_hook_crashes_in_an_hour_pass(tmp_path):
    minute = timedelta(minutes=1)
    _log(tmp_path / "boxes.jsonl", (minute, "hook-crash"), (2 * minute, "hook-crash"), (90 * minute, "hook-crash"))
    assert doctor.hook_crashes(tmp_path)["ok"] is True


def test_a_hook_crash_in_the_days_report_is_proposed_as_a_bug(tmp_path):
    now = _log(tmp_path / "boxes.jsonl", (timedelta(0), "hook-crash"))
    assert "a bug to report: the session hook failed" in boxes.report(tmp_path / "boxes.jsonl", now.date(), UTC)
