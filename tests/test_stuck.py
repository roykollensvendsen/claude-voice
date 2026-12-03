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


def test_the_same_call_refused_three_times_in_ten_minutes_is_stuck(world):
    clock, watch = world
    later(clock, watch, 0, seen(size=1))
    for size in (2, 3):
        watch.refused("s1", "h1")
        assert later(clock, watch, 60, seen(size=size)) == []
    watch.refused("s1", "h2")  # another call does not add up with it
    assert later(clock, watch, 60, seen(size=4)) == []
    watch.refused("s1", "h1")
    assert later(clock, watch, 60, seen(size=5)) == [("s1", "refused")]


def test_refusals_further_apart_than_the_window_do_not_add_up(world):
    clock, watch = world
    later(clock, watch, 0, seen(size=1))
    watch.refused("s1", "h1")
    clock.now += 6 * 60
    watch.refused("s1", "h1")
    clock.now += 6 * 60
    watch.refused("s1", "h1")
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
    f.write_text("[stuck]\nenabled = false\nwait_s = 30\nrefusals = 5\nrefusal_window_min = 2\nquiet_min = 45\n")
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
    f.write_text(f"[stuck]\n{body}\n")
    with pytest.raises(config.ConfigError, match=r"\[stuck\]"):
        config.load(f, env={"HOME": str(tmp_path)})


def test_a_session_that_stops_is_forgotten(world):
    clock, watch = world
    later(clock, watch, 0, seen("waiting"))
    later(clock, watch, 60)  # gone
    assert later(clock, watch, 60, seen("waiting")) == []
