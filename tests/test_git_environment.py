"""Tests that drive git never reach the repository the suite runs from.

Once the suite ran under `git rebase --exec` in a worktree, and git hands the command it runs
there `GIT_DIR`, the worktree's own folder in the main checkout's `.git`. A test that made a
repository of its own in a temporary folder made it there instead: a commit "Add a" landed on
the worktree, and `core.bare=true` on the main checkout, which the bridge runs from. So the
suite drops every variable git reads to find a repository before any test runs.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent

#: What a test that drives git does: a bare repository and a commit of its own, in its own folder.
DRIVES_GIT = """
import subprocess

def test_it_makes_repositories_of_its_own(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "--bare", "bare.git")
    git("init", "-q")
    (tmp_path / "a").write_text("a")
    git("add", "a")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "Add a")
"""


#: What the guard's tests check: a plain push to the user's own fork is let through.
JUDGES_A_PUSH = """
from claude_voice import guard

def test_a_push_to_the_users_own_fork_is_let_through():
    urls = {"fork": "https://github.com/someone/claude-voice"}
    assert guard.refusal("git push fork feature", "upstream/claude-voice", urls.get, lambda: "fork") is None
"""


def test_the_suite_judges_a_push_the_same_whatever_git_variables_the_shell_holds(tmp_path):
    # An editor's terminal sets GIT_ASKPASS; the guard then refused every push as not plain, and
    # 45 of its tests failed in such a shell whatever the change.
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_judges_a_push.py").write_text(JUDGES_A_PUSH, encoding="utf-8", newline="")
    env = {**os.environ, "GIT_ASKPASS": str(tmp_path / "askpass.exe"), "PYTHONPATH": str(ROOT / "tests")}
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "conftest",
        "test_judges_a_push.py",
    ]
    run = subprocess.run(command, cwd=suite, env=env, capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stdout[-2000:]


def _git(where: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=where, check=True, capture_output=True, text=True)
    return out.stdout.strip()


@pytest.mark.parametrize("names", [("GIT_DIR",), ("GIT_WORK_TREE",), ("GIT_DIR", "GIT_WORK_TREE")])
def test_a_test_that_drives_git_never_reaches_the_repository_git_s_own_variables_name(tmp_path, names):
    # A checkout and a worktree of it, standing for the main checkout and a session's worktree.
    real, worktree = tmp_path / "real", tmp_path / "worktree"
    real.mkdir()
    _git(real, "init", "-q")
    _git(real, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "one")
    _git(real, "worktree", "add", "-q", "--detach", str(worktree))
    before = (_git(real, "rev-parse", "HEAD"), _git(worktree, "rev-parse", "HEAD"))
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_drives_git.py").write_text(DRIVES_GIT, encoding="utf-8", newline="")
    # `git rebase --exec` in the worktree hands its command GIT_DIR; a work tree is named too.
    named = {"GIT_DIR": _git(worktree, "rev-parse", "--absolute-git-dir"), "GIT_WORK_TREE": str(worktree)}
    env = {**os.environ, **{name: named[name] for name in names}, "PYTHONPATH": str(ROOT / "tests")}
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "conftest", "test_drives_git.py"]
    run = subprocess.run(command, cwd=suite, env=env, capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stdout[-2000:]
    assert (_git(real, "rev-parse", "HEAD"), _git(worktree, "rev-parse", "HEAD")) == before
    assert _git(real, "config", "--get", "core.bare") == "false"
    assert _git(worktree, "status", "--porcelain") == ""


def test_the_suite_drops_every_variable_git_keeps_for_one_repository():
    """The list is git's own (`git rev-parse --local-env-vars`): what it clears itself before it
    works in another repository, such as a submodule."""
    import conftest

    local = _git(ROOT, "rev-parse", "--local-env-vars").split()
    assert set(local) <= set(conftest.GIT_REPOSITORY_VARIABLES)
