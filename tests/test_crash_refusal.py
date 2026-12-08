"""The suite's own checks on how tests of a safety hook's crash refusal are kept honest."""

from __future__ import annotations

import ast
import os
from pathlib import Path

import crash_guard
import pytest

TESTS = Path(__file__).resolve().parent
CHECKOUT = TESTS.parent
#: What a test file names when it runs a safety hook, and so needs the crash fixture over it.
HOOKS = ("session_hook", "hook_entry", "claude_voice import guard", "claude_voice.guard")
SKIPPED = {".venv", "node_modules", "__pycache__"}


def test_a_marked_test_that_never_checked_a_crash_refusal_fails():
    crash_guard.CHECKED.clear()
    with pytest.raises(AssertionError, match="never called crash_refused"):
        crash_guard.checked_a_crash("test_x")


def test_a_crash_refusal_check_wants_the_kind_in_the_reason():
    said = {"permissionDecision": "deny", "permissionDecisionReason": "the hook failed (KeyError)"}
    with pytest.raises(AssertionError):
        crash_guard.crash_refused(said, "RuntimeError")
    crash_guard.crash_refused(said, "KeyError")
    crash_guard.checked_a_crash("test_x")


#: A marked test that sees a real crash refusal of the push guard; {check} is what it checks.
MARKED = """
import pytest
from crash_guard import crash_refused
from claude_voice import guard


def _boom(*args, **kwargs):
    raise RuntimeError("boom")


@pytest.mark.crash_path
def test_marked(monkeypatch):
    monkeypatch.setattr(guard, "decide", _boom)
    said = guard.answer({{"tool_name": "Bash", "cwd": "/", "tool_input": {{"command": "ls"}}}}, "a/b")
    {check}
"""
ONLY_DENY = 'assert said["hookSpecificOutput"]["permissionDecision"] == "deny"'
THE_REASON = 'crash_refused(said["hookSpecificOutput"], "RuntimeError")'


def _run_marked(pytester, monkeypatch, check: str):
    """Runs one marked test in a suite of its own that loads the plugin by name, as the conftest does."""
    monkeypatch.setenv("PYTHONPATH", str(TESTS))
    pytester.makeconftest('pytest_plugins = ["crash_guard"]\n')
    pytester.makeini("[pytest]\nmarkers =\n    crash_path: a test of a hook's crash refusal\n")
    pytester.makepyfile(test_marked=MARKED.format(check=check))
    return pytester.runpytest_subprocess("-p", "no:cacheprovider", "--strict-markers")


def test_a_crash_path_test_that_checks_only_deny_fails_at_teardown(pytester, monkeypatch):
    """A marked test that sees a real crash refusal but checks only that it refused: the test body
    passes, and the plugin's fixture fails it after."""
    result = _run_marked(pytester, monkeypatch, ONLY_DENY)
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*test_marked is marked crash_path but never called crash_refused*"])


def test_a_crash_path_test_that_checks_the_reason_passes(pytester, monkeypatch):
    """The control: the same test checking the reason through crash_refused passes, with no error,
    so the inner suite really runs the plugin's fixture."""
    result = _run_marked(pytester, monkeypatch, THE_REASON)
    result.assert_outcomes(passed=1, errors=0)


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
    """This folder's conftest loads the plugin whose fixture makes a hook's failure fail the test;
    a hook test anywhere else would pass a crash off as a refusal."""
    assert hook_tests_outside(CHECKOUT, TESTS) == []
    assert "crash_guard" in _plugins_loaded(TESTS / "conftest.py")


def _plugins_loaded(conftest: Path) -> list[str]:
    """The plugins a conftest names in its pytest_plugins, as written."""
    for node in ast.parse(conftest.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["pytest_plugins"]:
            return list(ast.literal_eval(node.value))
    return []


def test_a_hook_test_outside_the_tests_folder_is_found(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_inside.py").write_text("from claude_voice import guard\n", encoding="utf-8", newline="")
    for folder in ("plugins/x", ".venv/lib", "node_modules/y"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "test_hook.py").write_text(
            "import claude_voice.hook_entry\n", encoding="utf-8", newline=""
        )
    (tmp_path / "plugins" / "x" / "test_other.py").write_text("import json\n", encoding="utf-8", newline="")
    assert hook_tests_outside(tmp_path, tmp_path / "tests") == [Path("plugins/x/test_hook.py")]
