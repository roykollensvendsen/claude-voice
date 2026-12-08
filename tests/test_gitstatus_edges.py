"""Git status at its edges: no git, a git that cannot start, a remote without a HEAD, and the cache."""

import subprocess

import pytest

from claude_voice import gitstatus


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)


def commit(folder, name):
    (folder / name).write_text("x", encoding="utf-8", newline="")
    git(folder, "add", name)
    git(folder, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", f"Add {name}")


def clone_of(tmp_path, branch):
    """A clone whose origin's only branch is `branch`, with origin's HEAD pointer removed."""
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", branch)
    commit(origin, "a")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    git(clone, "remote", "set-head", "origin", "-d")
    return clone


def test_a_computer_without_git_has_no_status(tmp_path, monkeypatch):
    monkeypatch.setattr(gitstatus.procs, "find", lambda name: None)
    assert gitstatus.read(tmp_path) is None


def test_a_git_that_cannot_start_gives_no_status_rather_than_an_error(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("exec format error")

    monkeypatch.setattr(gitstatus.safe_git, "run", broken)
    assert gitstatus.read(tmp_path) is None


@pytest.mark.parametrize("branch", ["main", "master"])
def test_a_remote_without_a_head_is_measured_against_its_main_or_master(tmp_path, branch):
    clone = clone_of(tmp_path, branch)
    assert gitstatus.read(clone)["main"] == {"name": f"origin/{branch}", "ahead": 0, "behind": 0}


def test_a_remote_with_neither_head_main_nor_master_has_no_main_branch(tmp_path):
    clone = clone_of(tmp_path, "trunk")
    assert gitstatus.read(clone)["main"] is None


def test_a_branch_git_cannot_count_against_gives_no_count(tmp_path):
    clone = clone_of(tmp_path, "main")
    assert gitstatus._ahead_behind(clone, "origin/no-such-branch") is None


def test_a_folder_is_asked_again_only_after_the_cache_runs_out(tmp_path, monkeypatch):
    asked, clock = [], [1000.0]
    monkeypatch.setattr(gitstatus, "_cache", {})
    monkeypatch.setattr(gitstatus, "read", lambda folder: asked.append(folder) or {"n": len(asked)})
    monkeypatch.setattr(gitstatus.time, "monotonic", lambda: clock[0])
    assert gitstatus.cached(tmp_path) == {"n": 1}
    clock[0] += gitstatus.CACHE_SECONDS - 1
    assert gitstatus.cached(tmp_path) == {"n": 1} and len(asked) == 1
    clock[0] += 1
    assert gitstatus.cached(tmp_path) == {"n": 2} and len(asked) == 2
