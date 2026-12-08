"""The mutation runner's own rules, each proven the way it proves everyone else's.

The runner switches off one line at a time and checks that the test named after that line's
rule goes red. Its own rules get rows too, run last, so each test here reads the runner fresh
from disk (`fresh_runner`) and sees the line it is about as it stands.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import time

import pytest
from fresh_runner import RUNNER, fresh_runner


def test_a_file_changed_during_the_run_is_never_restored_over(tmp_path):
    mutate = fresh_runner()
    path = tmp_path / "rule.py"
    path.write_text("edited while the suite ran\n", encoding="utf-8", newline="")
    assert mutate.restore(path, "original\n", "mutated\n") is False
    assert path.read_text(encoding="utf-8") == "edited while the suite ran\n"


def test_two_mutations_never_share_a_bytecode_cache(tmp_path, monkeypatch):
    """A suite run writes no compiled file, so the next mutation can't import the last one's."""
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    mutate = fresh_runner()
    project = tmp_path / "project"
    (project / "tests").mkdir(parents=True)
    (project / "tests" / "helper.py").write_text("ANSWER = 1\n", encoding="utf-8", newline="")
    (project / "tests" / "test_imports.py").write_text(
        "from helper import ANSWER\n\ndef test_it():\n    assert ANSWER == 1\n", encoding="utf-8", newline=""
    )
    monkeypatch.setattr(mutate, "ROOT", project)
    monkeypatch.setattr(mutate, "MUTATE_TMP", tmp_path / "mutate-tmp")
    assert mutate.run_suite() == (0, [], [])
    assert sorted(p.name for p in project.rglob("__pycache__")) == []


def test_a_coloured_failure_line_is_still_attributed(tmp_path, monkeypatch):
    mutate = fresh_runner()
    coloured = "\x1b[31mFAILED\x1b[0m tests/test_x.py::test_it[a] - assert\n\x1b[31m1 failed\x1b[0m in 0.1s\n"
    monkeypatch.setattr(mutate, "MUTATE_TMP", tmp_path / "mutate-tmp")
    monkeypatch.setattr(
        mutate.subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 1, stdout=coloured, stderr="")
    )
    assert mutate.run_suite() == (1, ["test_it"], [])


def test_failures_and_errors_both_count_as_tests_gone_red(tmp_path, monkeypatch):
    """A test that failed only at teardown, or a file that could not load, is on an ERROR line."""
    mutate = fresh_runner()
    printed = (
        "FAILED tests/test_x.py::test_it - assert 1 failed\n"
        "ERROR tests/test_x.py::test_other - teardown\n"
        "ERROR tests/test_y.py - ImportError\n"
        "1 failed, 1 passed, 2 errors in 0.1s\n"
    )
    monkeypatch.setattr(mutate, "MUTATE_TMP", tmp_path / "mutate-tmp")
    monkeypatch.setattr(
        mutate.subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 1, stdout=printed, stderr="")
    )
    assert mutate.run_suite() == (3, ["test_it"], ["tests/test_x.py::test_other", "tests/test_y.py"])


def test_an_empty_rule_table_is_not_a_crash(tmp_path, monkeypatch, capsys):
    mutate = fresh_runner()
    monkeypatch.setattr(mutate, "ROOT", tmp_path)
    monkeypatch.setattr(mutate, "ROWS", tmp_path / "scripts/mutations")
    monkeypatch.setattr(mutate, "RECOVERY", tmp_path / "scripts/.mutate-recovery.json")
    monkeypatch.setattr(mutate, "MUTATE_TMP", tmp_path / "mutate-tmp")
    monkeypatch.setattr(mutate, "stop_cleanly", lambda: None)
    monkeypatch.setattr(mutate, "all_rows", lambda: [])
    monkeypatch.setattr(sys, "argv", ["mutate.py"])
    assert mutate.main() == 0
    assert "no rules in scripts/mutations yet" in capsys.readouterr().out


def test_the_runner_s_own_rows_run_last():
    mutate = fresh_runner()
    rows = [
        {"name": "own one", "file": "scripts/mutate.py"},
        {"name": "other one", "file": "src/claude_voice/a.py"},
        {"name": "own two", "file": "scripts/mutate.py"},
        {"name": "other two", "file": "scripts/ratchet.py"},
    ]
    assert [r["name"] for r in mutate.in_order(rows)] == ["other one", "other two", "own one", "own two"]


#: A rule's own test that waits while its hold file is there, so a run can be killed mid-row.
HELD = """
import pathlib, time

def test_an_empty_rule_table_is_not_a_crash():
    while pathlib.Path({hold!r}).exists():
        time.sleep(0.1)
"""

ROW = """
[[rule]]
name = "an empty rule table is not a crash"
file = "scripts/mutate.py"
find = '^    if not rules:$'
replace = "    if False:"
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows replaces no process in place")
def test_a_run_killed_while_the_runner_is_switched_off_puts_it_back_and_starts_again(tmp_path):
    """The floor under every other repair: no row switches it off, so it is proven only here.

    A run killed during one of the runner's own rows leaves the runner itself mutated. The next
    run must put it back before anything the mutated file says is trusted, then start over.
    """
    project, hold = tmp_path / "project", tmp_path / "hold"
    (project / "tests").mkdir(parents=True)
    (project / "tests" / "test_held.py").write_text(HELD.format(hold=str(hold)), encoding="utf-8", newline="")
    row = project / "scripts/mutations/scripts/mutate.py/an-empty-rule-table-is-not-a-crash.toml"
    row.parent.mkdir(parents=True)
    row.write_text(ROW, encoding="utf-8", newline="")
    runner = project / "scripts/mutate.py"
    shutil.copyfile(RUNNER, runner)
    shared = pathlib.PurePosixPath("packages/voice-checks/src/voice_checks/left_behind.py")  # the runner loads it
    (project / shared).parent.mkdir(parents=True)
    shutil.copyfile(RUNNER.parent.parent / shared, project / shared)
    original = runner.read_bytes()
    env = {"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path), "HOME": str(tmp_path)}
    hold.touch()
    run = subprocess.Popen([sys.executable, str(runner)], cwd=project, env=env, stdout=subprocess.DEVNULL)
    try:
        recovery = project / "scripts/.mutate-recovery.json"
        deadline = time.monotonic() + 60
        while not (recovery.is_file() and runner.read_bytes() != original):
            assert time.monotonic() < deadline, "the run never switched its own line off"
            time.sleep(0.1)
        run.kill()
        run.wait(60)
    finally:
        run.kill()
        hold.unlink()
    assert json.loads(recovery.read_text(encoding="utf-8"))["file"] == "scripts/mutate.py"
    assert runner.read_bytes() != original  # the kill left the runner switched off

    again = subprocess.run(
        [sys.executable, str(runner)], cwd=project, env=env, capture_output=True, text=True, timeout=120, check=False
    )
    assert "repaired scripts/mutate.py, left mutated by a run that was killed; starting again" in again.stdout
    assert "an empty rule table is not a crash" in again.stdout.split("starting again", 1)[1]
    assert runner.read_bytes() == original
    assert not recovery.exists()


def test_a_runner_changed_since_it_was_left_mutated_is_not_touched(tmp_path, monkeypatch):
    mutate = fresh_runner()
    runner = tmp_path / "scripts/mutate.py"
    runner.parent.mkdir()
    runner.write_text("edited since\n", encoding="utf-8", newline="")
    recovery = tmp_path / "scripts/.mutate-recovery.json"
    kept = {"file": "scripts/mutate.py", "original": "original\n", "mutated": "mutated\n"}
    recovery.write_text(json.dumps(kept), encoding="utf-8", newline="")
    monkeypatch.setattr(mutate, "ROOT", tmp_path)
    monkeypatch.setattr(mutate, "RECOVERY", recovery)
    with pytest.raises(SystemExit, match=r"Put it back with: git -C .* restore scripts/mutate\.py"):
        mutate.check_self()
    assert runner.read_text(encoding="utf-8") == "edited since\n"
