"""The record of which role holds which issue (issue claims v1, #614)."""

from __future__ import annotations

import threading

import pytest

from claude_voice import claims
from claude_voice.store import Store

REPO = "owner/repo"
HOURS = 3600


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def book(tmp_path, idle=None, clock=None):
    """A claims record on a fresh store, with each role's idle seconds given by `idle`."""
    still = idle if idle is not None else {}
    return claims.Claims(Store(tmp_path / "b.db"), lambda role: still.get(role, 0.0), clock or Clock())


def events(book_):
    return [(e["event"], e["holder"]) for e in book_.log()]


def test_a_free_issue_is_won_by_the_first_role_that_claims_it(tmp_path):
    b = book(tmp_path)
    won = b.take(REPO, 7, "b5", ["src/a.py"])
    assert won.won and won.holder == "b5" and won.say == f"{REPO}#7 is yours."
    assert events(b) == [("taken", "b5")]
    [row] = b.live()
    assert (row["repo"], row["issue"], row["holder"], row["files"]) == (REPO, 7, "b5", ["src/a.py"])


def test_a_claim_held_by_another_role_is_refused_and_names_its_holder(tmp_path):
    b = book(tmp_path)
    b.take(REPO, 7, "b5", [])
    refused = b.take(REPO, 7, "b6", [])
    assert not refused.won and refused.holder == "b5"
    assert "b5" in refused.say
    assert [r["holder"] for r in b.live()] == ["b5"]


def test_the_holder_s_own_retry_wins_again_and_renews_the_claim(tmp_path):
    clock = Clock()
    b = book(tmp_path, clock=clock)
    b.take(REPO, 7, "b5", ["src/a.py"])
    clock.now += HOURS
    again = b.take(REPO, 7, "b5", ["src/b.py"])
    assert again.won
    [row] = b.live()
    assert row["renewed_at"] == clock.now
    assert row["files"] == ["src/a.py", "src/b.py"]


def test_a_claim_s_expected_files_grow_and_each_change_is_logged(tmp_path):
    b = book(tmp_path)
    b.take(REPO, 7, "b5", ["src/a.py"])
    b.take(REPO, 7, "b5", ["src/a.py"])
    b.take(REPO, 7, "b5", ["src/b.py"])
    assert events(b) == [("taken", "b5"), ("files", "b5")]


def test_two_roles_racing_for_one_free_issue_get_one_win(tmp_path):
    Store(tmp_path / "b.db")  # the schema, before the race
    results: list[claims.Answer] = []
    start = threading.Barrier(8)

    def race(role: str) -> None:
        mine = claims.Claims(Store(tmp_path / "b.db"), lambda _role: 0.0, Clock())
        start.wait()
        results.append(mine.take(REPO, 7, role, []))

    threads = [threading.Thread(target=race, args=(f"b{i}",)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r.won for r in results) == 1
    winner = next(r.holder for r in results if r.won)
    assert {r.holder for r in results} == {winner}


def test_roles_racing_for_one_free_issue_over_the_bridge_s_one_store_get_one_win(tmp_path):
    shared = claims.Claims(Store(tmp_path / "b.db"), lambda _role: 0.0, Clock())
    results: list[claims.Answer] = []
    start = threading.Barrier(8)

    def race(role: str) -> None:
        start.wait()
        results.append(shared.take(REPO, 7, role, []))

    threads = [threading.Thread(target=race, args=(f"b{i}",)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r.won for r in results) == 1
    assert len(shared.live()) == 1


def test_reading_the_claims_never_sees_another_thread_s_half_done_write(tmp_path):
    store = Store(tmp_path / "b.db")
    book = claims.Claims(store, lambda _role: None, Clock())
    seen: list[list] = []
    reader = threading.Thread(target=lambda: seen.append(book.live() + book.log()))
    with pytest.raises(RuntimeError), store.db:
        store.db.execute("INSERT INTO claims VALUES (?,?,?,?,?,?)", (REPO, 7, "b5", 0, 0, "[]"))
        store.db.execute("INSERT INTO claim_log VALUES (0, ?, 7, 'b5', 'taken', NULL)", (REPO,))
        reader.start()
        reader.join(0.5)  # a reader that does not wait its turn has read by now
        raise RuntimeError("the write is undone")
    reader.join()
    assert seen == [[]]


def test_opening_the_claims_record_never_commits_another_writer_s_half_done_write(tmp_path):
    store = Store(tmp_path / "b.db")
    store.db.execute("INSERT INTO settings VALUES ('half', '1', 0)")  # a write still open on the shared connection
    claims.Claims(store, lambda _role: None)
    store.db.rollback()
    assert store.db.execute("SELECT 1 FROM settings WHERE key = 'half'").fetchone() is None


def test_a_claim_lapses_only_after_two_hours_with_no_movement_and_no_renewal(tmp_path):
    clock, idle = Clock(), {"b5": 0.0}
    b = book(tmp_path, idle=idle, clock=clock)
    b.take(REPO, 7, "b5", [])
    clock.now += 3 * HOURS
    idle["b5"] = 1.9 * HOURS  # still moving within the last two hours
    assert not b.take(REPO, 7, "b6", []).won
    idle["b5"] = 2 * HOURS
    clock.now = 1000.0 + 1.5 * HOURS  # but renewed less than two hours ago
    b.take(REPO, 7, "b5", [])
    clock.now += 1.9 * HOURS
    assert not b.take(REPO, 7, "b6", []).won


def test_a_lapsed_claim_is_taken_over_logged_and_its_old_holder_told(tmp_path):
    clock, idle = Clock(), {"b5": 0.0}
    b = book(tmp_path, idle=idle, clock=clock)
    b.take(REPO, 7, "b5", [])
    clock.now += 2 * HOURS
    idle["b5"] = 2 * HOURS
    over = b.take(REPO, 7, "b6", ["src/c.py"])
    assert over.won and over.holder == "b6"
    assert over.told == ("b5", claims.TAKEN_OVER.format(repo=REPO, issue=7, holder="b6"))
    assert events(b) == [("taken", "b5"), ("taken over", "b6")]
    [row] = b.live()
    assert (row["holder"], row["files"]) == ("b6", ["src/c.py"])


def test_a_role_with_no_known_movement_never_lapses(tmp_path):
    clock = Clock()
    b = claims.Claims(Store(tmp_path / "b.db"), lambda _role: None, clock)
    b.take(REPO, 7, "b5", [])
    clock.now += 10 * HOURS
    assert not b.take(REPO, 7, "b6", []).won


def test_only_the_holder_releases_its_claim(tmp_path):
    b = book(tmp_path)
    b.take(REPO, 7, "b5", [])
    assert not b.release(REPO, 7, "b6")
    assert [r["holder"] for r in b.live()] == ["b5"]
    assert b.release(REPO, 7, "b5")
    assert b.live() == []
    assert events(b) == [("taken", "b5"), ("released", "b5")]


def test_the_owner_s_release_needs_a_reason_and_is_logged(tmp_path):
    b = book(tmp_path)
    b.take(REPO, 7, "b5", [])
    with pytest.raises(ValueError, match="reason"):
        b.release_by_owner(REPO, 7, "  ")
    assert b.release_by_owner(REPO, 7, "b5 moved on")
    assert b.live() == []
    [*_, last] = b.log()
    assert (last["event"], last["holder"], last["detail"]) == ("released by the owner", "b5", "b5 moved on")


def test_claims_whose_expected_files_overlap_are_listed_and_refuse_nothing(tmp_path):
    b = book(tmp_path)
    b.take(REPO, 7, "b5", ["src/claude_voice/*.py"])
    assert b.take(REPO, 8, "b6", ["src/claude_voice/claims.py"]).won
    b.take(REPO, 9, "b7", ["docs/x.md"])
    assert b.overlaps() == [((REPO, 7), (REPO, 8), "src/claude_voice/claims.py")]


@pytest.mark.parametrize(
    ("repo", "issue", "files"),
    [
        ("no-slash", 7, []),
        ("owner/repo", 0, []),
        ("owner/repo", 7, ["a\nb"]),
        ("owner/repo", 7, ["x" * 201]),
        ("owner/repo", 7, ["f"] * 51),
    ],
)
def test_a_claim_with_a_malformed_repo_issue_or_file_list_is_refused(tmp_path, repo, issue, files):
    b = book(tmp_path)
    with pytest.raises(ValueError):
        b.take(repo, issue, "b5", files)
    assert b.live() == []
