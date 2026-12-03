"""A builder role with no movement on a taken item: one line to its manager (#433, role stall v1)."""

import pytest

from claude_voice import backlog, role_stall

LIST = """\
- Fix the gripper
  b6: taken 10:15
- Paint the arm
  b5: taken 09:00
  done: merged
- Oil the wrist
  lane-x: taken 11:00
- Not taken yet
- Says the word taken in its text
  b9 has taken nothing
"""


def test_only_an_item_taken_and_not_done_names_a_role_at_work():
    assert backlog.taken(LIST) == {"b6", "lane-x"}


def test_a_taken_line_with_no_code_names_no_role():
    assert backlog.taken("- An item\n  taken 10:00\n") == set()


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def world():
    clock = Clock()
    return clock, role_stall.Watch(30, clock=clock)


def role(sessions, code="b6", name="Builder B6", programme="acme"):
    return role_stall.Taken(programme, code, name, tuple(sessions))


def busy(size=100, open_tool=False, sid="s1", status="busy"):
    return role_stall.Session(sid, status, size, open_tool)


def later(clock, watch, minutes, *roles):
    clock.now += minutes * 60
    return [(f.programme, f.name) for f in watch.look(list(roles))]


def test_a_role_with_no_movement_on_a_taken_item_tells_its_manager_once(world):
    clock, watch = world
    assert later(clock, watch, 0, role([busy()])) == []
    assert later(clock, watch, 29, role([busy()])) == []
    assert later(clock, watch, 1, role([busy()])) == [("acme", "Builder B6")]
    assert later(clock, watch, 30, role([busy()])) == []


def test_a_role_with_an_open_tool_call_is_never_told(world):
    clock, watch = world
    later(clock, watch, 0, role([busy(open_tool=True)]))
    assert later(clock, watch, 120, role([busy(open_tool=True)])) == []


def test_transcript_growth_ends_the_episode(world):
    clock, watch = world
    later(clock, watch, 0, role([busy()]))
    assert later(clock, watch, 30, role([busy()])) == [("acme", "Builder B6")]
    assert later(clock, watch, 1, role([busy(size=200)])) == []  # it moved
    assert later(clock, watch, 30, role([busy(size=200)])) == [("acme", "Builder B6")]


def test_one_moving_session_of_the_role_is_movement(world):
    clock, watch = world
    later(clock, watch, 0, role([busy(sid="s1"), busy(sid="s2")]))
    for size in (200, 300, 400):
        assert later(clock, watch, 15, role([busy(sid="s1"), busy(sid="s2", size=size)])) == []


def test_a_role_with_no_running_session_is_left_to_idle(world):
    clock, watch = world
    later(clock, watch, 0, role([]))
    assert later(clock, watch, 60, role([])) == []


def test_an_item_done_or_untaken_ends_the_episode(world):
    clock, watch = world
    later(clock, watch, 0, role([busy()]))
    assert later(clock, watch, 30, role([busy()])) == [("acme", "Builder B6")]
    later(clock, watch, 1)  # no longer taken
    later(clock, watch, 1, role([busy()]))
    assert later(clock, watch, 30, role([busy()])) == [("acme", "Builder B6")]


def test_the_line_holds_no_text_from_the_item():
    flag = role_stall.Flag("acme", "Builder B6", 30)
    assert flag.to_manager() == "Builder B6 has shown no movement for 30 min on a taken item."
