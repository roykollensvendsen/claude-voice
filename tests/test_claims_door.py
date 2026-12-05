"""The local door to the claims record, which proves who calls (issue claims v1 c1, #614)."""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

from claude_voice import claims, claims_door, denials, org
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


def test_a_role_woken_with_cv_up_is_refused_its_release_and_told_the_next_step(monkeypatch, tmp_path):
    book = record(tmp_path)
    claims_door.answer(book, "b5", line(do="claim", repo=REPO, issue=7))
    tree(monkeypatch, (800, "8000", False))  # b5 woken: a new claude, while its record names the old one
    woken = claims_door.identify(12345, lambda _pid: True, lambda: ROLES)
    said = claims_door.answer(book, woken, line(do="release", repo=REPO, issue=7))
    assert said["ok"] is False
    assert "cv up" in said["say"] and "start_role" in said["say"] and "two hours" in said["say"]
    assert [r["holder"] for r in book.live()] == ["b5"]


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


def test_only_the_old_holder_of_a_lapsed_claim_is_told_it_was_taken_over(tmp_path):
    now = [1000.0]
    book = claims.Claims(Store(tmp_path / "b.db"), lambda _role: claims.LAPSE_SECONDS, clock=lambda: now[0])
    told: list[tuple[str, str]] = []

    def tell(old: str, said: str) -> None:
        told.append((old, said))

    claims_door.answer(book, "b5", line(do="claim", repo=REPO, issue=7), tell=tell)
    assert not claims_door.answer(book, "b6", line(do="claim", repo=REPO, issue=7), tell=tell)["ok"]
    assert told == []  # renewed just now, so not lapsed
    now[0] += claims.LAPSE_SECONDS
    assert claims_door.answer(book, "b6", line(do="claim", repo=REPO, issue=7), tell=tell)["ok"]
    assert told == [("b5", claims.TAKEN_OVER.format(repo=REPO, issue=7, holder="b6"))]


def manager(role: str) -> bool:
    return role == "lead"


def test_a_manager_role_frees_another_role_s_claim_with_a_logged_reason(tmp_path):
    book = record(tmp_path)
    claims_door.answer(book, "b5", line(do="claim", repo=REPO, issue=7))
    said = claims_door.answer(book, "lead", line(do="free", repo=REPO, issue=7, reason="b5 ended"), manager)
    assert said == {"ok": True, "say": f"{REPO}#7 is free again."}
    assert book.live() == []
    [*_, freed] = book.log()
    assert (freed["event"], freed["holder"], freed["detail"]) == ("released by lead", "b5", "b5 ended")


def test_only_a_launched_manager_role_frees_another_role_s_claim(tmp_path):
    book = record(tmp_path)
    claims_door.answer(book, "b5", line(do="claim", repo=REPO, issue=7))
    free = line(do="free", repo=REPO, issue=7, reason="b5 ended")
    assert claims_door.answer(book, None, free, manager) == {"ok": False, "say": claims_door.NOT_BOUND}
    assert claims_door.answer(book, "b6", free, manager) == {"ok": False, "say": claims_door.NOT_MANAGER}
    blank = line(do="free", repo=REPO, issue=7, reason=" ")
    assert claims_door.answer(book, "lead", blank, manager)["ok"] is False
    assert [r["holder"] for r in book.live()] == ["b5"]


@pytest.mark.parametrize("reason", [None, 7, ["b5 ended"], {"why": "b5 ended"}, False])
def test_a_manager_s_free_needs_its_reason_as_words(tmp_path, reason):
    book = record(tmp_path)
    claims_door.answer(book, "b5", line(do="claim", repo=REPO, issue=7))
    said = claims_door.answer(book, "lead", line(do="free", repo=REPO, issue=7, reason=reason), manager)
    assert said == {"ok": False, "say": claims_door.MALFORMED}
    assert [r["holder"] for r in book.live()] == ["b5"]


def test_a_launched_role_manages_claims_only_where_the_org_file_codes_its_role_as_manager():
    chart = org.Chart(
        [
            org.Programme(
                code="cv",
                name="claude-voice",
                roles=(
                    org.Role("manager", "Manager", sessions=("cv-work",)),
                    org.Role("builder", "Builder", sessions=("cv-b5",)),
                ),
            )
        ]
    )
    assert claims_door.is_manager(chart, ["lead", "cv-work"])
    assert not claims_door.is_manager(chart, ["b5", "cv-b5"])
    assert not claims_door.is_manager(chart, ["stranger"])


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


@pytest.mark.skipif(sys.platform != "linux", reason="the door needs SO_PEERCRED")
def test_the_door_s_listening_socket_is_never_handed_to_a_child_process(tmp_path):
    async def run() -> list[bool]:
        server = await claims_door.serve(record(tmp_path), tmp_path / "run" / "claims.sock", lambda _pid: None)
        assert server is not None
        try:
            return [s.get_inheritable() for s in server.sockets]
        finally:
            server.close()
            await server.wait_closed()

    assert asyncio.run(run()) == [False]


@pytest.mark.skipif(sys.platform == "win32", reason="on Windows the door is unavailable, as the next test shows")
def test_asking_with_no_bridge_listening_says_so(tmp_path):
    said = claims_door.ask(tmp_path / "none.sock", {"do": "claim", "repo": REPO, "issue": 7})
    assert said == {"ok": False, "say": claims_door.NO_BRIDGE}


def test_on_windows_asking_says_the_door_is_unavailable_instead_of_failing(tmp_path, monkeypatch):
    monkeypatch.setattr(claims_door.sys, "platform", "win32")
    said = claims_door.ask(tmp_path / "none.sock", {"do": "claim", "repo": REPO, "issue": 7})
    assert said == {"ok": False, "say": claims_door.NO_DOOR_HERE}
