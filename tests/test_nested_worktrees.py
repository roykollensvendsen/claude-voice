"""A task's worktree inside the clone stays out of the clone's own checks (sessions-live c1).

Each builder keeps its task folders under ``.worktrees/`` in its clone, excluded through the
clone's ``.git/info/exclude``. These tests build such a clone and show that git, ruff and
pytest each leave the nested worktree alone, while a check run inside it sees its own files.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: A file ruff would flag, so a check that reached into the worktree could not pass quietly.
UNUSED_IMPORT = "import os\n"


def _git(folder: Path, *args: str) -> str:
    command = ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", "-C", str(folder), *args]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def _clone_with_a_task(tmp_path: Path) -> tuple[Path, Path]:
    clone = tmp_path / "clone"
    clone.mkdir()
    _git(clone, "init", "-q", "-b", "main")
    (clone / "pyproject.toml").write_text("[tool.ruff]\nline-length = 120\n", encoding="utf-8", newline="")
    (clone / "own.py").write_text("VALUE = 1\n", encoding="utf-8", newline="")
    _git(clone, "add", ".")
    _git(clone, "commit", "-q", "-m", "first")
    exclude = clone / ".git" / "info" / "exclude"
    exclude.write_text(exclude.read_text(encoding="utf-8") + ".worktrees/\n", encoding="utf-8", newline="")
    _git(clone, "worktree", "add", "-q", "-b", "task", ".worktrees/task")
    task = clone / ".worktrees" / "task"
    (task / "task.py").write_text(UNUSED_IMPORT, encoding="utf-8", newline="")
    return clone, task


def _ruff_files(folder: Path) -> list[str]:
    command = [sys.executable, "-m", "ruff", "check", "--show-files", "."]
    shown = subprocess.run(command, cwd=folder, check=True, capture_output=True, text=True).stdout
    return [line.strip() for line in shown.splitlines() if line.strip()]


def test_the_clone_stays_clean_in_git_with_a_task_worktree_inside_it(tmp_path: Path) -> None:
    clone, _ = _clone_with_a_task(tmp_path)
    assert _git(clone, "status", "--porcelain", "--untracked-files=all") == ""


def test_ruff_run_from_the_clone_never_reaches_into_its_worktrees(tmp_path: Path) -> None:
    clone, _ = _clone_with_a_task(tmp_path)
    shown = _ruff_files(clone)
    assert any(line.endswith("own.py") for line in shown), shown
    assert not any(".worktrees" in line for line in shown), shown


def test_ruff_run_inside_a_task_worktree_checks_that_worktrees_own_files(tmp_path: Path) -> None:
    _, task = _clone_with_a_task(tmp_path)
    shown = _ruff_files(task)
    assert any(line.endswith("task.py") for line in shown), shown


def test_pytest_collects_only_the_tests_folder_so_a_nested_worktree_is_never_collected() -> None:
    options = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["pytest"]["ini_options"]
    assert options["testpaths"] == ["tests"]
