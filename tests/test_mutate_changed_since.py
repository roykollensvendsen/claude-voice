"""A batch can run the mutation check on just the rows it adds or changes (#565).

The full run takes about 45 minutes in CI and reports only totals. On batch 3 one rule survived,
and finding it took a throwaway script. Running only the new rows finds it in minutes, before a push.
"""

import importlib.util
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).parent.parent


def _mutate():
    spec = importlib.util.spec_from_file_location("mutate", ROOT / "scripts/mutate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mutate = _mutate()


def row(name, find="^x$"):
    return {"name": name, "file": "src/a.py", "find": find, "replace": "pass"}


def toml(rule):
    return "\n".join(["[[rule]]", *(f"{key} = {value!r}" for key, value in rule.items()), ""])


def git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
    )


def put(repo, rule):
    path = repo / "scripts/mutations" / mutate.row_path(rule)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(toml(rule), encoding="utf-8", newline="")


def test_only_rows_added_or_changed_are_new():
    kept, changed, added = row("a kept rule"), row("a changed rule"), row("an added rule")
    before = [kept, row("a changed rule", find="^old$")]
    assert mutate.new_or_changed([kept, changed, added], before) == [changed, added]


def test_the_rows_changed_since_a_commit_are_read_from_git(tmp_path):
    git(tmp_path, "init", "-q")
    put(tmp_path, row("a kept rule"))
    put(tmp_path, row("a changed rule", find="^old$"))
    git(tmp_path, "add", "-A")
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "rows")
    put(tmp_path, row("a changed rule"))
    put(tmp_path, row("an added rule"))
    names = [rule["name"] for rule in mutate.changed_since("HEAD", root=tmp_path)]
    assert names == ["a changed rule", "an added rule"]


def committed_rows(repo):
    repo.mkdir(exist_ok=True)
    git(repo, "init", "-q")
    put(repo, row("a kept rule"))
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "rows")


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in monitor is a shell script")
def test_reading_the_changed_rows_starts_no_file_monitor_the_repository_names(tmp_path):
    repo, started = tmp_path / "repo", tmp_path / "started"
    committed_rows(repo)
    monitor = tmp_path / "monitor.sh"
    monitor.write_text(f"#!/bin/sh\ntouch '{started}'\n", encoding="utf-8", newline="")
    monitor.chmod(0o755)
    git(repo, "config", "core.fsmonitor", str(monitor))
    mutate.changed_since("HEAD", root=repo)
    assert not started.exists()


def test_a_ref_that_names_no_commit_is_refused_before_git_reads_it(tmp_path):
    committed_rows(tmp_path)
    with pytest.raises(SystemExit, match="not a commit"):
        mutate.changed_since("no-such-branch", root=tmp_path)


@pytest.mark.parametrize("flag", ["--json", "--write"])
def test_a_run_over_changed_rows_writes_no_evidence(monkeypatch, capsys, tmp_path, flag):
    monkeypatch.setattr(sys, "argv", ["mutate.py", "--changed-since", "HEAD", flag, str(tmp_path / "out")])
    with pytest.raises(SystemExit) as stopped:
        mutate.main()
    assert stopped.value.code == 2
    assert "only some rows, so it writes no evidence" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_a_ref_that_git_would_read_as_an_option_is_refused(monkeypatch, capsys, tmp_path):
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["mutate.py", f"--changed-since=--output={out}"])
    with pytest.raises(SystemExit) as stopped:
        mutate.main()
    assert stopped.value.code == 2
    assert "a commit, not an option" in capsys.readouterr().err
    assert not out.exists()
