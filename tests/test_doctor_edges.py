"""The edges of the health check: this computer's own answers, and replies it cannot read."""

import json
import os
import subprocess
import sys

import pytest

from claude_voice import doctor, procs


class Tailscale:
    """A computer with Tailscale installed that answers one command."""

    def __init__(self, code=0, out=""):
        self.code, self.out = code, out

    def which(self, name):
        return f"/usr/bin/{name}"

    def run(self, *command):
        return self.code, self.out


def test_a_program_that_is_not_installed_answers_as_the_shell_would(monkeypatch):
    monkeypatch.setattr(procs, "find", lambda name: None)
    assert doctor.RealHost().run("tailscale", "status") == (127, "")


def test_a_program_that_cannot_be_started_is_a_failure_with_no_output(monkeypatch):
    def fails(*args, **how):
        raise subprocess.TimeoutExpired("tailscale", 20)

    monkeypatch.setattr(procs, "find", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(doctor.subprocess, "run", fails)
    assert doctor.RealHost().run("tailscale", "status") == (1, "")


def test_a_folder_is_trusted_only_when_claude_code_s_own_file_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    folder = tmp_path / "work"
    folder.mkdir()
    assert doctor.RealHost().trusted(folder) is False
    (tmp_path / ".claude.json").write_text("not json", encoding="utf-8")
    assert doctor.RealHost().trusted(folder) is False
    trusted = {"projects": {str(folder.resolve()): {"hasTrustDialogAccepted": True}}}
    (tmp_path / ".claude.json").write_text(json.dumps(trusted), encoding="utf-8")
    assert doctor.RealHost().trusted(folder) is True


def test_a_tailscale_status_that_is_not_json_is_not_running():
    found = doctor._tailscale(Tailscale(0, "not json"))
    assert found["ok"] is False


def test_a_forward_target_with_a_port_that_is_not_a_number_leads_nowhere():
    assert doctor._leads_to("127.0.0.1:8811", 8811)
    assert not doctor._leads_to("localhost:not-a-port", 8811)


@pytest.mark.skipif(sys.platform == "win32", reason="a dangling symlink needs no extra rights only off Windows")
def test_a_status_line_file_that_cannot_be_read_counts_as_none(tmp_path):
    folder = tmp_path / doctor.STATUSLINE_FILE
    folder.mkdir()
    os.symlink(tmp_path / "gone.json", folder / "one.json")
    assert doctor._statusline(tmp_path)["ok"] is False
