"""The suite's own checks on how tests of a safety hook's crash refusal are kept honest."""

from __future__ import annotations

import os
from pathlib import Path

import crash_refusal
import pytest

TESTS = Path(__file__).resolve().parent
CHECKOUT = TESTS.parent
#: What a test file names when it runs a safety hook, and so needs the crash fixture over it.
HOOKS = ("session_hook", "hook_entry", "claude_voice import guard", "claude_voice.guard")
SKIPPED = {".venv", "node_modules", "__pycache__"}


def test_a_marked_test_that_never_checked_a_crash_refusal_fails():
    crash_refusal.CHECKED.clear()
    with pytest.raises(AssertionError, match="never called crash_refused"):
        crash_refusal.checked_a_crash("test_x")


def test_a_crash_refusal_check_wants_the_kind_in_the_reason():
    said = {"permissionDecision": "deny", "permissionDecisionReason": "the hook failed (KeyError)"}
    with pytest.raises(AssertionError):
        crash_refusal.crash_refused(said, "RuntimeError")
    crash_refusal.crash_refused(said, "KeyError")
    crash_refusal.checked_a_crash("test_x")


def _test_files(root: Path):
    for folder, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if not name.startswith(".") and name not in SKIPPED]
        for name in files:
            if name.startswith("test_") and name.endswith(".py"):
                yield Path(folder) / name


def hook_tests_outside(checkout: Path, tests: Path) -> list[Path]:
    """Test files under `checkout` that run a safety hook but lie outside `tests`."""
    return [
        path.relative_to(checkout)
        for path in _test_files(checkout)
        if tests not in path.parents and any(hook in path.read_text(encoding="utf-8") for hook in HOOKS)
    ]


def test_every_test_file_that_runs_a_safety_hook_sits_under_the_crash_fixture():
    """The fixture that makes a hook's failure fail the test lives in this folder's conftest; a
    hook test anywhere else would pass a crash off as a refusal."""
    assert hook_tests_outside(CHECKOUT, TESTS) == []
    assert (TESTS / "conftest.py").read_text(encoding="utf-8").count("def hook_crashes_fail_the_test(") == 1


def test_a_hook_test_outside_the_tests_folder_is_found(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_inside.py").write_text("from claude_voice import guard\n", encoding="utf-8")
    for folder in ("plugins/x", ".venv/lib", "node_modules/y"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "test_hook.py").write_text("import claude_voice.hook_entry\n", encoding="utf-8")
    (tmp_path / "plugins" / "x" / "test_other.py").write_text("import json\n", encoding="utf-8")
    assert hook_tests_outside(tmp_path, tmp_path / "tests") == [Path("plugins/x/test_hook.py")]
