"""The tmux side of renaming a session: finding its pane, and typing and renaming there.

No test here may reach a real tmux server: a stray keystroke or rename would land in a live
session's pane. Every test runs with `subprocess.run` replaced, and fails if it is called
with anything this file did not expect.
"""

import subprocess

import pytest

from claude_voice import renames


@pytest.fixture(autouse=True)
def no_real_tmux(monkeypatch):
    """Every call that would have started a process, kept here instead of run."""
    calls = []

    def run(command, **how):
        calls.append((command, how))
        return subprocess.CompletedProcess(command, 0, stdout="from the fake\n", stderr="")

    monkeypatch.setattr(renames.subprocess, "run", run)
    return calls


class Runner:
    """A tmux runner that answers a listing with `listing`, or raises `fails`."""

    def __init__(self, listing="", fails=None):
        self.listing, self.fails, self.commands = listing, fails, []

    def __call__(self, command):
        self.commands.append(command)
        if self.fails:
            raise self.fails
        return self.listing


def test_the_default_runner_waits_five_seconds_and_returns_what_tmux_printed(no_real_tmux):
    assert renames.Tmux()._run(["tmux", "list-panes"]) == "from the fake\n"
    assert no_real_tmux == [
        (["tmux", "list-panes"], {"check": True, "capture_output": True, "text": True, "timeout": 5})
    ]


def test_a_session_s_pane_is_found_by_the_process_running_directly_in_it(no_real_tmux):
    listing = "41 other %1\n42 work %7 extra\n42 work %3\nnot a line\n"
    runner = Runner(listing)
    assert renames.Tmux(run=runner).pane(42) == ("work", "%3")
    assert renames.Tmux(run=runner).pane(4) is None
    assert runner.commands[0] == ["tmux", "list-panes", "-a", "-F", "#{pane_pid} #{session_name} #{pane_id}"]
    assert no_real_tmux == []


@pytest.mark.parametrize("fails", [OSError("no tmux"), subprocess.CalledProcessError(1, "tmux")])
def test_no_pane_is_found_when_tmux_cannot_be_asked(fails, no_real_tmux):
    assert renames.Tmux(run=Runner(fails=fails)).pane(42) is None
    assert no_real_tmux == []


def test_text_is_typed_as_it_is_and_then_sent_with_enter(no_real_tmux):
    runner = Runner()
    renames.Tmux(run=runner).type("%3", "/rename new-name")
    assert runner.commands == [
        ["tmux", "send-keys", "-t", "%3", "-l", "/rename new-name"],
        ["tmux", "send-keys", "-t", "%3", "Enter"],
    ]
    assert no_real_tmux == []


def test_a_tmux_session_is_renamed_by_its_exact_name(no_real_tmux):
    runner = Runner()
    renames.Tmux(run=runner).rename("old", "new")
    assert runner.commands == [["tmux", "rename-session", "-t", "=old", "new"]]
    assert no_real_tmux == []
