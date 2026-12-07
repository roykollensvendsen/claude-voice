"""The software page's own calls to git and GitHub's command line, when they are missing or fail.

Both programs are faked: nothing here starts git or gh, and nothing reaches the network.
"""

import subprocess
from pathlib import Path

import pytest

from claude_voice import software

GH = "/usr/bin/gh"
#: The suite stubs `_gh` out for every test (conftest's no_github); these tests try the real one.
real_gh = software._gh


class Program:
    """A fake program: answers with `out` and `code`, or raises `fails`; keeps each call."""

    def __init__(self, out="", code=0, fails=None):
        self.out, self.code, self.fails, self.calls = out, code, fails, []

    def __call__(self, *args, **how):
        self.calls.append((args, how))
        if self.fails:
            raise self.fails
        return subprocess.CompletedProcess(args, self.code, stdout=self.out, stderr="")


@pytest.fixture
def gh(monkeypatch):
    """GitHub's command line, found and faked; set its answer on the returned Program."""
    program = Program()
    monkeypatch.setattr(software.procs, "find", lambda name: GH if name == "gh" else None)
    monkeypatch.setattr(software.subprocess, "run", program)
    return program


def test_git_is_asked_in_the_repository_and_its_output_returned(monkeypatch):
    git = Program(out="abc\n")
    monkeypatch.setattr(software.procs, "find", lambda name: None)
    monkeypatch.setattr(software.safe_git, "run", git)
    assert software._git(Path("/work/repo"), "rev-parse", "HEAD") == "abc\n"
    args, how = git.calls[0]
    assert args == ("-C", "/work/repo", "rev-parse", "HEAD")
    assert how == {"git": "git", "capture_output": True, "text": True, "timeout": 30, "check": False}


@pytest.mark.parametrize(
    "git",
    [Program(code=128), Program(fails=OSError("no git")), Program(fails=subprocess.TimeoutExpired("git", 30))],
    ids=["refuses", "missing", "too-slow"],
)
def test_git_that_refuses_or_cannot_run_gives_nothing(git, monkeypatch):
    monkeypatch.setattr(software.procs, "find", lambda name: "/usr/bin/git")
    monkeypatch.setattr(software.safe_git, "run", git)
    assert software._git(Path("/work/repo"), "log") is None


def test_without_gh_nothing_is_asked_and_nothing_is_known(monkeypatch):
    ran = Program()
    monkeypatch.setattr(software.procs, "find", lambda name: None)
    monkeypatch.setattr(software.subprocess, "run", ran)
    assert real_gh(["run", "list"]) is None
    assert software.latest_run("owner/repo") is None
    assert ran.calls == []


def test_gh_gives_its_output_when_it_succeeds_and_nothing_when_it_fails(gh):
    gh.out = "listed\n"
    assert real_gh(["run", "list"]) == "listed\n"
    assert gh.calls[0] == (
        ([GH, "run", "list"],),
        {"capture_output": True, "text": True, "timeout": 60, "check": False},
    )
    gh.code = 1
    assert real_gh(["run", "list"]) is None
    gh.fails = subprocess.TimeoutExpired("gh", 60)
    assert real_gh(["run", "list"]) is None


@pytest.mark.parametrize(
    ("listed", "ids"),
    [(None, []), ("not json", []), ('[{"id": 1}]', []), ('[{"databaseId": null}]', []), ('[{"databaseId": "7"}]', [7])],
)
def test_run_ids_are_read_from_gh_s_list_and_an_unreadable_list_gives_none(listed, ids):
    assert software._run_ids(listed) == ids


def test_the_latest_run_of_the_checks_is_the_first_gh_lists(gh):
    gh.out = '[{"conclusion": "success", "status": "completed", "url": "u1"}, {"conclusion": "failure"}]'
    assert software.latest_run("owner/repo", "dev") == {"conclusion": "success", "status": "completed", "url": "u1"}
    (argv,), how = gh.calls[0]
    assert argv == [
        GH, "run", "list", "--repo", "owner/repo", "--branch", "dev",
        "--workflow", "checks", "--limit", "1", "--json", "conclusion,status,url",
    ]  # fmt: skip
    assert how == {"capture_output": True, "text": True, "timeout": 30, "check": False}


@pytest.mark.parametrize(
    "answer",
    [
        Program(out="[]"),
        Program(out=""),
        Program(out="[{}]", code=1),
        Program(out="not json"),
        Program(fails=OSError()),
    ],
    ids=["no-runs", "nothing-printed", "gh-refuses", "unreadable", "cannot-start"],
)
def test_no_latest_run_is_known_when_gh_has_none_or_cannot_say(answer, monkeypatch):
    monkeypatch.setattr(software.procs, "find", lambda name: GH)
    monkeypatch.setattr(software.subprocess, "run", answer)
    assert software.latest_run("owner/repo") is None
