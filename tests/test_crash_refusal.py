"""The suite's own checks on how tests of a safety hook's crash refusal are kept honest."""

from __future__ import annotations

import ast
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


ONLY_DENY = """
import pytest
from claude_voice import guard


def _boom(*args, **kwargs):
    raise RuntimeError("boom")


@pytest.mark.crash_path
def test_only_deny(monkeypatch):
    monkeypatch.setattr(guard, "decide", _boom)
    said = guard.answer({"tool_name": "Bash", "cwd": "/", "tool_input": {"command": "ls"}}, "a/b")
    assert said["hookSpecificOutput"]["permissionDecision"] == "deny"
"""


def _crash_fixture_alone() -> str:
    """The suite's crash fixture and its stand-in, as their source stands in the conftest, without
    the rest of the conftest."""
    source = (TESTS / "conftest.py").read_text(encoding="utf-8")
    found = {node.name: node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)}
    stand_in = ast.get_source_segment(source, found["_crash_rises"])
    fixture = ast.get_source_segment(source, found["hook_crashes_fail_the_test"])
    head = "import crash_refusal\nimport pytest\n\n"
    return f"{head}{stand_in}\n\n@pytest.fixture(autouse=True)\n{fixture}\n"


def test_a_crash_path_test_that_checks_only_deny_fails_at_teardown(pytester):
    """The suite's own setup, run on a marked test that sees a real crash refusal but checks only
    that it refused: the test body passes, and the fixture fails it after."""
    pytester.makeconftest(_crash_fixture_alone())
    pytester.makepyfile(crash_refusal=(TESTS / "crash_refusal.py").read_text(encoding="utf-8"))
    pytester.makeini("[pytest]\nmarkers =\n    crash_path: a test of a hook's crash refusal\n")
    pytester.makepyfile(test_only_deny=ONLY_DENY)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--strict-markers")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*test_only_deny is marked crash_path but never called crash_refused*"])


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
