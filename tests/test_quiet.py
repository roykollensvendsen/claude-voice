"""A manager gone quiet while work is taken or waits: when the voice is told (#433)."""

import pytest
from test_idle import MIN, ORG, QUEUE, Clock, chart, idle_since, session

from claude_voice import backlog, quiet

#: QUEUE has one item taken, two waiting and one blocked.
SAID = "Acme Robots: the manager has been silent 30 minutes while 1 item is taken and 2 wait."


@pytest.fixture
def world(tmp_path):
    (tmp_path / "acme" / ".claude").mkdir(parents=True)
    state = tmp_path / "state"
    state.mkdir()
    (state / "queue.md").write_text(QUEUE, encoding="utf-8", newline="")
    clock = Clock()
    watch = quiet.Watch(state, clock=clock, hour=lambda t: clock.hour)
    return tmp_path, state, clock, watch


def look(world, rows, text=ORG):
    home, _, _, watch = world
    c = chart(home, text)
    return [flag.to_voice() for flag in watch.look(c, rows, c.placer())]


def boss(clock, minutes, status="idle"):
    return session("acme-boss", status, since=idle_since(clock, minutes))


def test_an_item_taken_and_not_done_counts_as_taken():
    text = "1. a\n   lane1: taken 10:00\n2. b\n   lane2: taken 10:05\n   done: it\n3. c\n"
    counts = backlog.count(text)
    assert (counts.waiting, counts.blocked, counts.taken) == (1, 0, 1)


def test_a_silent_manager_with_work_taken_or_waiting_is_told_once_per_episode(world):
    _, _, clock, _ = world
    assert look(world, [boss(clock, 31)]) == [SAID]
    clock.now += MIN
    assert look(world, [boss(clock, 32)]) == []


def test_a_manager_is_silent_only_when_all_its_sessions_are_idle_that_long(world):
    _, _, clock, _ = world
    assert look(world, [boss(clock, 29)]) == [], "not yet 30 minutes"
    for status in ("busy", "waiting"):
        clock.now += MIN
        assert look(world, [boss(clock, 90, status)]) == [], f"a {status} manager is not silent"
    clock.now += MIN
    assert look(world, []) == [], "no manager running: nobody to call silent"


def test_nothing_is_told_when_nothing_is_taken_or_waits(world):
    _, state, clock, _ = world
    (state / "queue.md").write_text("1. one\n   done: it\n2. two\n   blocked: why\n", encoding="utf-8", newline="")
    assert look(world, [boss(clock, 90)]) == []


def test_an_episode_ends_when_the_manager_works_again(world):
    _, _, clock, _ = world
    assert look(world, [boss(clock, 31)]) == [SAID]
    clock.now += MIN
    assert look(world, [boss(clock, 0, "busy")]) == []
    clock.now += 31 * MIN
    assert look(world, [boss(clock, 31)]) == [SAID]


def test_the_voice_hears_of_a_silent_manager_at_night_only_in_the_morning(world):
    _, _, clock, _ = world
    clock.hour = 2
    assert look(world, [boss(clock, 31)]) == []
    clock.now += MIN
    clock.hour = 8
    assert look(world, [boss(clock, 32)]) == [SAID]
