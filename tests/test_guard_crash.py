"""The push guard answers every shell command, even when its own code fails: it refuses, and
says what to do next. A guard that stopped with an error would give no answer at all."""

from __future__ import annotations

import io
import json
import subprocess
import sys

import pytest

from claude_voice import guard

UPSTREAM = "acme/bridge"
# Every test here is of the guard failing, so each sees the real crash refusal.
pytestmark = pytest.mark.crash_path


def _boom(*args, **kwargs):
    raise RuntimeError("boom")


@pytest.mark.parametrize("command", ["ls", "git push origin my-branch"])
def test_a_guard_that_cannot_decide_refuses_and_says_what_to_do(tmp_path, monkeypatch, command):
    monkeypatch.setattr(guard, "decide", _boom)
    hook_input = {"tool_name": "Bash", "cwd": str(tmp_path), "tool_input": {"command": command}}
    said = guard.answer(hook_input, UPSTREAM)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny"
    assert "(RuntimeError)" in said["permissionDecisionReason"]
    assert "tell the manager" in said["permissionDecisionReason"]


def test_a_guard_that_fails_outside_its_judges_still_refuses(monkeypatch, capsys):
    monkeypatch.setattr(guard, "answer", _boom)
    monkeypatch.setattr(sys, "argv", ["guard", "--upstream", UPSTREAM])
    hook_input = {"tool_name": "Bash", "cwd": "/", "tool_input": {"command": "ls"}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(hook_input)))
    assert guard.main() == 0
    said = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny" and "(RuntimeError)" in said["permissionDecisionReason"]


def test_a_guard_whose_helpers_cannot_load_refuses_every_command(tmp_path):
    """Started as Claude Code starts it, with one of the files it imports made to fail."""
    start = (
        "import sys, runpy; sys.modules['claude_voice.home_repo'] = None; "
        "runpy.run_module('claude_voice.guard', run_name='__main__')"
    )
    hook_input = {"tool_name": "Bash", "cwd": str(tmp_path), "tool_input": {"command": "ls"}}
    out = subprocess.run(
        [sys.executable, "-I", "-c", start, "--upstream", UPSTREAM],
        input=json.dumps(hook_input),
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    said = json.loads(out.stdout)["hookSpecificOutput"]
    assert said["permissionDecision"] == "deny"
    assert "(ModuleNotFoundError)" in said["permissionDecisionReason"]
