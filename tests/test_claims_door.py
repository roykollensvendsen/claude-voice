"""The local door to the claims record, which proves who calls (issue claims v1 c1, #614)."""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

from claude_voice import claims, claims_door, denials
from claude_voice.store import Store

REPO = "owner/repo"
B5 = denials.Proc(500, "5000")
B6 = denials.Proc(600, "6000")
ROLES = [("b5", B5), ("b6", B6)]


def record(tmp_path):
    return claims.Claims(Store(tmp_path / "b.db"), lambda _role: 0.0)


def tree(monkeypatch, found):
    """The nearest claude ancestor every caller has: (pid, start, nested), or None."""
    monkeypatch.setattr(claims_door.lineage, "nearest", lambda pid, wanted: found)


def line(**request) -> bytes:
    return (json.dumps(request) + "\n").encode()


def test_a_caller_bound_to_a_launched_role_is_that_role(monkeypatch):
    tree(monkeypatch, (500, "5000", False))
    assert claims_door.identify(12345, lambda _pid: True, lambda: ROLES) == "b5"


def test_a_call_from_a_process_bound_to_no_launched_role_is_refused(monkeypatch, tmp_path):
    tree(monkeypatch, (700, "7000", False))  # a claude the bridge never launched
    assert claims_door.identify(12345, lambda _pid: True, lambda: ROLES) is None
    tree(monkeypatch, (500, "4999", False))  # b5's pid, reused by another process
    assert claims_door.identify(12345, lambda _pid: True, lambda: ROLES) is None
    tree(monkeypatch, None)  # no claude above the caller at all
    assert claims_door.identify(12345, lambda _pid: True, lambda: ROLES) is None
    tree(monkeypatch, (500, "5000", True))  # a claude run inside another claude
    assert claims_door.identify(12345, lambda _pid: True, lambda: ROLES) is None
    book = record(tmp_path)
    said = claims_door.answer(book, None, line(do="claim", repo=REPO, issue=7))
    assert said == {"ok": False, "say": claims_door.NOT_BOUND}
    assert book.live() == []


def test_a_claim_or_release_in_another_role_s_name_is_impossible(tmp_path):
    book = record(tmp_path)
    said = claims_door.answer(book, "b5", line(do="claim", repo=REPO, issue=7, holder="b6"))
    assert said["ok"]
    assert [r["holder"] for r in book.live()] == ["b5"]
    said = claims_door.answer(book, "b6", line(do="release", repo=REPO, issue=7, holder="b5"))
    assert not said["ok"]
    assert [r["holder"] for r in book.live()] == ["b5"]


def test_the_door_claims_renews_and_releases_for_the_proven_role(tmp_path):
    book = record(tmp_path)
    assert claims_door.answer(book, "b5", line(do="claim", repo=REPO, issue=7, files=["src/a.py"])) == {
        "ok": True,
        "say": f"{REPO}#7 is yours.",
    }
    refused = claims_door.answer(book, "b6", line(do="claim", repo=REPO, issue=7))
    assert refused == {"ok": False, "say": f"{REPO}#7 is held by b5."}
    assert claims_door.answer(book, "b5", line(do="release", repo=REPO, issue=7))["ok"]
    assert book.live() == []


@pytest.mark.parametrize(
    "raw",
    [
        b"not json\n",
        b"[]\n",
        line(do="steal", repo=REPO, issue=7),
        line(do="claim", repo="nope", issue=7),
        line(do="claim", repo=REPO, issue="7"),
        line(do="claim", repo=REPO, issue=7, files="src/a.py"),
    ],
)
def test_a_malformed_request_is_refused_and_changes_nothing(tmp_path, raw):
    book = record(tmp_path)
    said = claims_door.answer(book, "b5", raw)
    assert said["ok"] is False and said["say"]
    assert book.live() == []


@pytest.mark.skipif(sys.platform != "linux", reason="the door needs SO_PEERCRED")
def test_the_door_answers_over_its_socket_with_the_kernel_s_word_for_the_caller(tmp_path):
    book = record(tmp_path)
    path = tmp_path / "run" / "claims.sock"
    seen: list[int | None] = []

    def who(pid: int | None) -> str | None:
        seen.append(pid)
        return "b5" if pid == os.getpid() else None

    async def run() -> dict:
        server = await claims_door.serve(book, path, who)
        assert server is not None
        try:
            request = {"do": "claim", "repo": REPO, "issue": 7}
            return await asyncio.to_thread(claims_door.ask, path, request)
        finally:
            server.close()
            await server.wait_closed()

    said = asyncio.run(run())
    assert said == {"ok": True, "say": f"{REPO}#7 is yours."}
    assert seen == [os.getpid()]
    assert oct(path.parent.stat().st_mode & 0o777) == oct(0o700)


def test_asking_with_no_bridge_listening_says_so(tmp_path):
    said = claims_door.ask(tmp_path / "none.sock", {"do": "claim", "repo": REPO, "issue": 7})
    assert said == {"ok": False, "say": claims_door.NO_BRIDGE}
