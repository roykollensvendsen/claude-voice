"""The edges of the activity view: broken transcript lines, odd /proc files, and scopes it cannot serve."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from test_activity import T0, clock, iso, machine, make, on, prompt, use, write  # noqa: F401  (fixtures)

from claude_voice import activity
from claude_voice.activity import Live, Minutes, ProcTree, read_transcript


def fresh() -> tuple[Live, Minutes]:
    return Live("one", "voice", "work", 4000), Minutes()


def counted(minutes: Minutes) -> dict[str, int]:
    """Every count the minutes hold, summed over minutes and sessions."""
    out: dict[str, int] = {}
    for row in minutes.take().values():
        for key, value in row.items():
            if key not in ("org", "role"):
                out[key] = out.get(key, 0) + value
    return out


# --- reading a transcript ---


def test_a_line_that_is_not_json_or_has_no_time_is_passed_over(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text(
        "not json\n" + json.dumps({**use(T0, "c1"), "timestamp": "soon"}) + "\n", encoding="utf-8", newline=""
    )
    write(path, use(T0, "c2", name="Read", msg="m2"))
    live, minutes = fresh()
    read_transcript(path, live, minutes, since=0)
    assert list(live.calls) == ["c2"] and counted(minutes)["n_read"] == 1


def test_a_transcript_that_is_missing_is_read_as_nothing(tmp_path):
    live, minutes = fresh()
    read_transcript(tmp_path / "gone.jsonl", live, minutes, since=0)
    assert live.offsets == {} and minutes.take() == {}


def test_of_a_long_transcript_first_seen_only_whole_lines_of_its_tail_are_read(tmp_path, monkeypatch):
    path = tmp_path / "t.jsonl"
    write(path, use(T0, "early", msg="m1"), use(T0 + 1, "late", msg="m2"))
    monkeypatch.setattr(activity, "FIRST_LOOK_BYTES", len(json.dumps(use(T0 + 1, "late", msg="m2"))) + 20)
    live, minutes = fresh()
    read_transcript(path, live, minutes, since=0)
    assert list(live.calls) == ["late"]


def test_a_line_still_being_written_waits_for_the_next_look(tmp_path):
    path = tmp_path / "t.jsonl"
    write(path, use(T0, "c1", msg="m1"))
    line = json.dumps(use(T0 + 1, "c2", msg="m2"))
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write(line[:40])
    live, minutes = fresh()
    live.offsets[str(path)] = (path.stat().st_ino, 0)
    read_transcript(path, live, minutes, since=0)
    assert list(live.calls) == ["c1"]
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write(line[40:] + "\n")
    read_transcript(path, live, minutes, since=0)
    assert list(live.calls) == ["c1", "c2"]


def test_a_message_without_an_id_counts_no_tokens(tmp_path):
    entry = use(T0, "c1")
    del entry["message"]["id"]
    path = tmp_path / "t.jsonl"
    write(path, entry)
    live, minutes = fresh()
    read_transcript(path, live, minutes, since=0)
    assert "tok_in" not in counted(minutes) and live.tokens == {}


def test_only_the_newest_message_ids_are_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr(activity, "SEEN_MESSAGES", 2)
    path = tmp_path / "t.jsonl"
    write(path, *(use(T0 + n, f"c{n}", msg=f"m{n}") for n in range(3)))
    live, minutes = fresh()
    read_transcript(path, live, minutes, since=0)
    assert list(live.tokens) == ["m1", "m2"]


def test_a_meta_line_from_the_user_does_not_start_a_turn(tmp_path):
    path = tmp_path / "t.jsonl"
    write(path, {**prompt(T0), "isMeta": True})
    live, minutes = fresh()
    read_transcript(path, live, minutes, since=0)
    assert live.turn_started is None
    write(path, prompt(T0 + 5))
    read_transcript(path, live, minutes, since=0)
    assert live.turn_started == T0 + 5


# --- /proc ---


@pytest.mark.skipif(sys.platform == "win32", reason="the kernel's units are asked only where there is a /proc")
def test_the_kernel_is_asked_for_its_clock_rate_and_page_size_at_the_first_look(tmp_path):
    tree = ProcTree(tmp_path)
    assert tree._units() and tree.hz > 0 and tree.page_kb > 0


def proc(tmp_path: Path) -> ProcTree:
    (tmp_path / "uptime").write_text("100.0 0\n", encoding="utf-8", newline="")
    return ProcTree(tmp_path, hz=100, page_kb=4)


def stat(tmp_path: Path, pid: int, cpu: int = 0) -> Path:
    folder = tmp_path / str(pid)
    folder.mkdir()
    fields = ["S", 1, *([0] * 9), cpu, 0, 0, 0, 20, 0, 1, 0, 0, 0, 256]
    (folder / "stat").write_text(f"{pid} (claude) " + " ".join(map(str, fields)) + "\n", encoding="utf-8", newline="")
    return folder


def test_a_process_that_is_gone_is_left_out_of_a_look(tmp_path):
    assert proc(tmp_path).sample([4000]) == {}


def test_a_kernel_with_no_children_lists_reads_only_the_process_itself(tmp_path):
    tree = proc(tmp_path)
    folder = stat(tmp_path, 4000, cpu=50)
    (folder / "task" / "4000").mkdir(parents=True)  # a thread, but no list of its children
    assert tree._listed(4000) is None
    assert tree.sample([4000])[4000].cpu_ms == 500


def test_a_children_list_that_cannot_be_read_is_passed_over(tmp_path):
    tree = proc(tmp_path)
    folder = stat(tmp_path, 4000)
    for thread, said in (("4000", "not a pid"), ("4001", "4100 ")):
        (folder / "task" / thread).mkdir(parents=True)
        (folder / "task" / thread / "children").write_text(said, encoding="utf-8", newline="")
    assert tree._listed(4000) == [4100]


# --- the view ---


def test_a_second_look_within_ten_seconds_reads_nothing_new(tmp_path, machine, clock):  # noqa: F811
    path = machine.session("one", "voice")
    act = make(tmp_path, machine, clock)
    on(act)
    act.tick()
    write(path, use(clock.now, "c1"))
    clock.go(activity.INTERVAL - 2)
    act.tick()
    assert act.sessions["one"].calls == {}


def test_a_switch_still_on_after_a_restart_starts_its_stretch_at_the_first_look(tmp_path, machine, clock):  # noqa: F811
    machine.session("one", "voice")
    on(make(tmp_path, machine, clock))
    clock.go(60)
    again = make(tmp_path, machine, clock)
    assert again.is_on() and again.since is None
    again.tick()
    assert again.since == clock.now


def test_with_no_programme_shown_no_scope_is_served(tmp_path, machine, clock):  # noqa: F811
    act = make(tmp_path, machine, clock, phone_orgs=())
    on(act)
    assert act.series("all", "1h", local=False) is None


def test_what_runs_now_is_not_served_for_an_unknown_scope(tmp_path, machine, clock):  # noqa: F811
    act = make(tmp_path, machine, clock)
    on(act)
    assert act.now("session:nobody", local=True) is None
    assert act.now("all", local=True) == {"at": activity.local_iso(clock.now), "sessions": []}


def test_iso_times_match_the_transcripts_own():
    assert activity._ts(iso(T0)) == T0 and activity._ts("soon") is None
