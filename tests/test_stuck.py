"""A session that can't ask, stuck: the three conditions, a spell said once, and who hears (#414)."""

import pytest

from claude_voice import stuck

LIMITS = stuck.Limits(wait_s=90, refusals=3, refusal_window_min=10, quiet_min=10)


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def world():
    clock = Clock()
    return clock, stuck.Watch(LIMITS, clock=clock)


def seen(status="busy", size=100, open_tool=False, session="s1", role="Builder B6", programme="cv"):
    return stuck.Seen(session, role, programme, status, size, open_tool)


def later(clock, watch, seconds, *rows):
    clock.now += seconds
    return [(s.seen.session, s.condition) for s in watch.look(list(rows))]


def test_a_session_waiting_past_the_limit_asks_a_question(world):
    clock, watch = world
    assert later(clock, watch, 0, seen("waiting")) == []
    assert later(clock, watch, 89, seen("waiting")) == []
    assert later(clock, watch, 2, seen("waiting")) == [("s1", "asks")]


def test_after_a_restart_a_session_already_waiting_is_told_within_the_limit_and_one_poll(world):
    """The bridge's first look starts the count, so a wait from before a restart is told
    no later than wait_s plus one poll after that look: within the two minutes promised."""
    clock, watch = world
    poll, first = 30, clock.now
    said_at = None
    for _ in range(10):
        if later(clock, watch, 0, seen("waiting")):
            said_at = clock.now
            break
        clock.now += poll
    assert said_at is not None and said_at - first <= LIMITS.wait_s + poll <= 120


def test_the_same_call_refused_three_times_in_ten_minutes_is_stuck(world):
    clock, watch = world
    later(clock, watch, 0, seen(size=1))
    for size in (2, 3):
        watch.refusal_seen("s1", "h1")
        assert later(clock, watch, 60, seen(size=size)) == []
    watch.refusal_seen("s1", "h2")  # another call does not add up with it
    assert later(clock, watch, 60, seen(size=4)) == []
    watch.refusal_seen("s1", "h1")
    assert later(clock, watch, 60, seen(size=5)) == [("s1", "refused")]


def test_refusals_further_apart_than_the_window_do_not_add_up(world):
    clock, watch = world
    later(clock, watch, 0, seen(size=1))
    watch.refusal_seen("s1", "h1")
    clock.now += 6 * 60
    watch.refusal_seen("s1", "h1")
    clock.now += 6 * 60
    watch.refusal_seen("s1", "h1")
    assert later(clock, watch, 0, seen(size=2)) == []


def test_a_busy_session_with_no_new_output_for_ten_minutes_is_quiet(world):
    clock, watch = world
    later(clock, watch, 0, seen())
    assert later(clock, watch, 599, seen()) == []
    assert later(clock, watch, 1, seen()) == [("s1", "quiet")]


def test_a_busy_session_whose_transcript_grows_is_not_stuck(world):
    clock, watch = world
    for size in range(100, 2000, 100):
        assert later(clock, watch, 300, seen(size=size)) == []


def test_an_open_tool_call_is_never_no_movement(world):
    clock, watch = world
    later(clock, watch, 0, seen(open_tool=True))
    assert later(clock, watch, 40 * 60, seen(open_tool=True)) == []


def test_a_spell_is_said_once_until_the_session_moves(world):
    clock, watch = world
    later(clock, watch, 0, seen("waiting"))
    assert later(clock, watch, 91, seen("waiting")) == [("s1", "asks")]
    for _ in range(5):
        assert later(clock, watch, 30, seen("waiting")) == []
    assert later(clock, watch, 1, seen("busy", size=200)) == []  # it moved: the spell ends
    later(clock, watch, 1, seen("waiting", size=200))
    assert later(clock, watch, 91, seen("waiting", size=200)) == [("s1", "asks")]


def test_what_the_voice_hears_names_the_role_and_never_the_call():
    asks = stuck.Spell(seen("waiting"), "asks").to_voice(LIMITS)
    refused = stuck.Spell(seen(), "refused").to_voice(LIMITS)
    quiet = stuck.Spell(seen(), "quiet").to_voice(LIMITS)
    assert asks == "Builder B6 can't ask, but asks a question, and is stuck."
    assert refused == "Builder B6 is stuck: the same call was refused 3 times in 10 minutes."
    assert quiet == "Builder B6 is stuck: busy 10 minutes with nothing new in its conversation."


def test_a_quiet_session_reaches_the_voice_only_while_the_owner_is_away():
    assert stuck.Spell(seen(), "quiet").needs_away
    assert not stuck.Spell(seen(), "asks").needs_away and not stuck.Spell(seen(), "refused").needs_away


def test_the_peer_line_is_fixed_and_names_the_role_from_the_roles_table():
    spell = stuck.Spell(seen(role="Builder B6"), "quiet")
    assert spell.peer_line() == "Builder B6 is stuck; don't wait on it."


def test_the_peer_line_goes_only_to_the_other_running_sessions_of_the_same_programme():
    running = [
        stuck.Peer("s1", "cv", "b6"),  # the stuck one
        stuck.Peer("s2", "cv", "manager"),
        stuck.Peer("s3", "cv", "b5"),
        stuck.Peer("s3", "cv", "b5"),  # the same session under a second placement
        stuck.Peer("s4", "other", "x"),
        stuck.Peer("s5", "", "loose"),
    ]
    assert stuck.peers(stuck.Spell(seen(), "quiet"), running) == ["manager", "b5"]


def test_a_session_in_no_programme_has_no_peers():
    running = [stuck.Peer("s2", "", "loose")]
    assert stuck.peers(stuck.Spell(seen(programme=""), "quiet"), running) == []


def test_the_stuck_settings_change_each_threshold(tmp_path):
    from claude_voice import config

    default = config.load(tmp_path / "none.toml", env={"HOME": str(tmp_path)}).stuck
    assert default == config.Stuck(True, 90, 3, 10, 10)
    f = tmp_path / "c.toml"
    f.write_text(
        "[stuck]\nenabled = false\nwait_s = 30\nrefusals = 5\nrefusal_window_min = 2\nquiet_min = 45\n",
        encoding="utf-8",
        newline="",
    )
    chosen = config.load(f, env={"HOME": str(tmp_path)}).stuck
    assert chosen == config.Stuck(False, 30, 5, 2, 45)
    assert chosen.limits() == stuck.Limits(30, 5, 2, 45)


@pytest.mark.parametrize(
    "body",
    [
        "enabled = 1",
        "wait_s = 0",
        "wait_s = -5",
        'wait_s = "90"',
        "wait_s = true",
        "refusals = 0",
        "refusals = 2.5",
        "refusal_window_min = 0",
        "quiet_min = -1",
    ],
)
def test_a_stuck_setting_that_is_not_a_positive_number_is_refused(tmp_path, body):
    from claude_voice import config

    f = tmp_path / "c.toml"
    f.write_text(f"[stuck]\n{body}\n", encoding="utf-8", newline="")
    with pytest.raises(config.ConfigError, match=r"\[stuck\]"):
        config.load(f, env={"HOME": str(tmp_path)})


def _lines(path, *entries):
    import json

    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8", newline="")
    return path


def _assistant(*content):
    return {"type": "assistant", "message": {"content": list(content)}}


def _result(tool_id):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id}]}}


def test_the_transcript_shows_its_size_and_whether_a_tool_call_is_still_open(tmp_path):
    use = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}
    running = _lines(tmp_path / "a.jsonl", _assistant({"type": "text", "text": "hi"}), _assistant(use))
    assert stuck.transcript_state(running) == (running.stat().st_size, True)
    done = _lines(tmp_path / "b.jsonl", _assistant(use), _result("t1"))
    assert stuck.transcript_state(done)[1] is False
    talk = _lines(tmp_path / "c.jsonl", _assistant({"type": "text", "text": "done"}))
    assert stuck.transcript_state(talk)[1] is False


def test_entries_that_are_not_turns_do_not_hide_an_open_tool_call(tmp_path):
    use = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}
    path = _lines(tmp_path / "a.jsonl", _assistant(use), {"type": "system", "subtype": "x"}, {"type": "progress"})
    assert stuck.transcript_state(path)[1] is True


def test_a_missing_or_broken_transcript_is_empty_and_closed(tmp_path):
    assert stuck.transcript_state(tmp_path / "none.jsonl") == (0, False)
    broken = tmp_path / "x.jsonl"
    broken.write_text('{"type": "assistant", "mess\n', encoding="utf-8", newline="")
    assert stuck.transcript_state(broken)[1] is False


def test_the_same_call_gives_the_same_key_and_another_call_another():
    assert stuck.call_key("Bash", {"command": "ls"}) == stuck.call_key("Bash", {"command": "ls"})
    assert stuck.call_key("Bash", {"command": "ls"}) != stuck.call_key("Bash", {"command": "pwd"})
    assert stuck.call_key("Bash", {"command": "ls"}) != stuck.call_key("Read", {"command": "ls"})


def test_every_matched_refusal_is_counted_for_a_stuck_session(tmp_path, monkeypatch):
    """Each refusal matched to its record reaches the watcher, also the repeats the queue keeps once."""
    import os

    import test_hook_records as h

    from claude_voice import denials, hook_records, phone_hook

    me = denials.Proc(os.getpid(), hook_records.lineage.start_ticks(os.getpid()))
    (tmp_path / "projects" / "-home-x").mkdir(parents=True)
    seen_refusals = []
    found = hook_records.Refusals(
        tmp_path / "projects",
        tmp_path / "state.json",
        phone_hook.call_hash,
        lambda: {h.SESSION: ("manager", me)},
        lambda pid: False,
        matched=seen_refusals.append,
    )
    path = tmp_path / "projects" / "-home-x" / f"{h.SESSION}.jsonl"
    for n in (1, 2, 3):
        h.recorded(found, me, f"t{n}", "touch made.txt", monkeypatch)
        h.transcript_lines(path, f"t{n}", "touch made.txt")
        found.scan()
    assert len(found.queue.rows) == 1
    assert [(r.session, r.tool) for r in seen_refusals] == [(h.SESSION, "Bash")] * 3


def test_a_session_that_stops_is_forgotten(world):
    clock, watch = world
    later(clock, watch, 0, seen("waiting"))
    later(clock, watch, 60)  # gone
    assert later(clock, watch, 60, seen("waiting")) == []


def test_refusals_of_a_session_the_watch_does_not_see_are_forgotten(world):
    clock, watch = world
    watch.refusal_seen("other", "h1")  # a session the bridge did not launch from a role that never asks
    watch.refusal_seen("s1", "h1")
    later(clock, watch, 0, seen())
    assert set(watch.refusals) == {("s1", "h1")}


def test_a_refused_call_with_no_refusal_left_in_the_window_is_dropped(world):
    clock, watch = world
    later(clock, watch, 0, seen(size=1))
    watch.refusal_seen("s1", "h1")
    later(clock, watch, 11 * 60, seen(size=2))
    assert watch.refusals == {}
