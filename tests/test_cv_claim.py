"""cv claim and cv release: a role asks the bridge's claims door from its own terminal (#614)."""

from __future__ import annotations

import os
import sys

import pytest

from claude_voice import claims_door, cv, phone_hook

PLACE = "/run/claims.sock"


@pytest.fixture
def door(monkeypatch):
    """The door as cv reaches it: every request is kept, and the answer is what the test sets."""
    sent: list[tuple[object, dict]] = []
    answer = {"ok": True, "say": "owner/repo#7 is yours."}

    def ask(path, request):
        sent.append((path, request))
        return dict(answer)

    monkeypatch.setattr(phone_hook, "claims_socket", lambda: PLACE)
    monkeypatch.setattr(claims_door, "ask", ask)
    return sent, answer


def test_cv_claim_asks_the_door_for_the_issue_and_its_expected_files(door, capsys):
    sent, _ = door
    assert cv.main(["claim", "owner/repo", "7", "--file", "src/a.py", "--file", "tests/test_a.py"]) == 0
    assert sent == [
        (PLACE, {"do": "claim", "repo": "owner/repo", "issue": 7, "files": ["src/a.py", "tests/test_a.py"]})
    ]
    assert capsys.readouterr().out == "owner/repo#7 is yours.\n"


def test_cv_release_asks_the_door_to_release_the_issue(door, capsys):
    sent, answer = door
    answer["say"] = "owner/repo#7 released."
    assert cv.main(["release", "owner/repo", "7"]) == 0
    assert sent == [(PLACE, {"do": "release", "repo": "owner/repo", "issue": 7, "files": []})]
    assert capsys.readouterr().out == "owner/repo#7 released.\n"


def test_cv_free_asks_the_door_to_free_any_claim_with_a_reason(door, capsys):
    sent, answer = door
    answer["say"] = "owner/repo#7 is free again."
    assert cv.main(["free", "owner/repo", "7", "--reason", "b5 ended"]) == 0
    assert sent == [(PLACE, {"do": "free", "repo": "owner/repo", "issue": 7, "files": [], "reason": "b5 ended"})]
    assert capsys.readouterr().out == "owner/repo#7 is free again.\n"
    with pytest.raises(SystemExit):
        cv.main(["free", "owner/repo", "7"])  # a free with no reason never reaches the door
    assert len(sent) == 1


def test_a_refused_claim_says_why_and_exits_with_an_error(door, capsys):
    _, answer = door
    answer.update(ok=False, say="owner/repo#7 is held by b6.")
    assert cv.main(["claim", "owner/repo", "7"]) == 1
    out = capsys.readouterr()
    assert out.out == "" and out.err == "cv: owner/repo#7 is held by b6.\n"


def test_cv_claim_with_no_place_for_the_door_says_no_bridge_listens(monkeypatch, capsys):
    monkeypatch.setattr(phone_hook, "claims_socket", lambda: None)
    assert cv.main(["claim", "owner/repo", "7"]) == 1
    assert capsys.readouterr().err == f"cv: {claims_door.NO_BRIDGE}\n"


@pytest.mark.skipif(sys.platform == "win32", reason="there is no runtime folder on Windows")
def test_the_bridge_and_cv_name_the_same_claims_socket(tmp_path):
    (tmp_path / str(os.getuid())).mkdir(mode=0o700)
    found = phone_hook.claims_socket(tmp_path)
    assert found is not None and found == phone_hook.record_socket(tmp_path).with_name("claims.sock")
    assert phone_hook.claims_socket(tmp_path / "none") is None
