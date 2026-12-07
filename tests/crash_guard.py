"""A pytest plugin that keeps tests of the safety hooks honest about a hook's own failure.

A safety hook refuses a command when it fails while checking it. In a test of a refusal rule,
that refusal would pass for the rule's own, so the fixture here makes a hook's failure go on up
instead, and the test errors. A test of the crash path itself is marked `crash_path` and sees the
real refusal. So that the opt-out never hides a test that only sees "deny", every marked test must
check the refusal through `crash_refused`, and the fixture fails a marked test that never did.

tests/conftest.py loads this module by name, and so does the suite in tests/test_crash_refusal.py
that proves it, so a rename breaks both at once.
"""

from __future__ import annotations

from typing import Any

import pytest

#: What each marked test has checked so far; the fixture empties it before the test.
CHECKED: list[str] = []


def crash_refused(said: dict[str, Any], kind: str) -> None:
    """`said` is a hook's hookSpecificOutput: a refusal whose reason names the failure's kind."""
    assert said["permissionDecision"] == "deny", said
    assert f"({kind})" in said["permissionDecisionReason"], said
    CHECKED.append(kind)


def checked_a_crash(test: str) -> None:
    """Called after a marked test: it must have checked a crash refusal's reason at least once."""
    assert CHECKED, f"{test} is marked crash_path but never called crash_refused"


def _crash_rises(*args, **kwargs):
    """Stands in for a safety hook's crash refusal: the failure goes on up, so the test errors."""
    failed = next((arg for arg in args if isinstance(arg, BaseException)), kwargs.get("failed"))
    if failed is None:
        raise  # noqa: PLE0704 - called inside the hook's own except, so this is its failure
    raise failed


@pytest.fixture(autouse=True)
def hook_crashes_fail_the_test(request, monkeypatch):
    """A hook's failure fails an unmarked test; a marked test fails unless it checked the reason."""
    if request.node.get_closest_marker("crash_path"):
        CHECKED.clear()
        yield
        checked_a_crash(request.node.name)
        return
    from claude_voice import guard, hook_entry, session_hook

    monkeypatch.setattr(session_hook, "_crashed", _crash_rises)
    monkeypatch.setattr(guard, "_crashed", _crash_rises)
    monkeypatch.setattr(hook_entry, "_refused", _crash_rises)
    yield
