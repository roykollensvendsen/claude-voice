"""The one check a test of a safety hook's crash refusal makes on what the hook said.

Such a test is marked `crash_path`, which switches off the fixture that makes a hook's failure
raise. So that the opt-out never hides a test that only sees "deny", every marked test must
call `crash_refused`, and the fixture fails a marked test that never did.
"""

from __future__ import annotations

from typing import Any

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
