"""The owner's yes for one refused call, used once (#413)."""

from __future__ import annotations

import threading

from claude_voice import denials, grants
from claude_voice.store import Store

SESSION = "11111111-2222-3333-4444-555555555555"
A = denials.Proc(4242, "777")
ROW = denials.Row("Q1", SESSION, "", "Bash", "h1", "touch made.txt", False)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def kept(clock=None, store=None):
    store = store or Store(":memory:")
    return grants.Grants(store.db, clock or Clock()), store


def test_a_grant_fits_only_its_own_session_process_tool_and_call():
    g, _ = kept()
    g.give(ROW, A, "s1")
    assert g.take("other-session", A, "Bash", "h1") is None
    assert g.take(SESSION, denials.Proc(4243, "777"), "Bash", "h1") is None
    assert g.take(SESSION, denials.Proc(4242, "778"), "Bash", "h1") is None  # the pid used again
    assert g.take(SESSION, A, "Edit", "h1") is None
    assert g.take(SESSION, A, "Bash", "h2") is None
    assert g.take(SESSION, A, "Bash", "h1") == "Q1"


def test_a_grant_is_found_and_used_up_in_one_statement():
    g, _ = kept()
    g.give(ROW, A, "s1")
    assert g.take(SESSION, A, "Bash", "h1") == "Q1"
    assert g.take(SESSION, A, "Bash", "h1") is None


def test_two_uses_at_once_give_one_yes(tmp_path):
    store = Store(tmp_path / "bridge.db")
    g, _ = kept(store=store)
    g.give(ROW, A, "s1")
    got, start = [], threading.Barrier(8)

    def use():
        start.wait()
        got.append(g.take(SESSION, A, "Bash", "h1"))

    threads = [threading.Thread(target=use) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(got) == 8 and got.count("Q1") == 1 and got.count(None) == 7


def test_a_grant_older_than_fifteen_minutes_is_never_used():
    clock = Clock()
    g, _ = kept(clock)
    g.give(ROW, A, "s1")
    clock.now += grants.GRANT_SECONDS + 1
    assert g.take(SESSION, A, "Bash", "h1") is None
    assert [line["event"] for line in g.log()] == ["yes", "expired"]


def test_a_restart_of_the_bridge_ends_every_grant(tmp_path):
    store = Store(tmp_path / "bridge.db")
    g, _ = kept(store=store)
    g.give(ROW, A, "s1")
    again = grants.Grants(Store(tmp_path / "bridge.db").db, Clock())
    assert again.take(SESSION, A, "Bash", "h1") is None
    assert [line["event"] for line in again.log()] == ["yes", "ended"]


def test_the_log_names_the_row_and_the_sign_in_and_never_holds_the_call():
    g, _ = kept()
    g.note("offered", ROW)
    g.give(ROW, A, "sign-in-1")
    g.take(SESSION, A, "Bash", "h1")
    log = g.log()
    assert [(x["event"], x["row"], x["signin"]) for x in log] == [
        ("offered", "Q1", ""),
        ("yes", "Q1", "sign-in-1"),
        ("used", "Q1", ""),
    ]
    assert all(ROW.shown not in str(line) for line in log)
