"""One builder idle with nothing held while work waits: its manager hears once (idle builders v1.1, #614)."""

from __future__ import annotations

import pytest

from claude_voice import idle, org

NOW = 1_000_000.0
MIN = 60


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


MANAGER = org.Role("manager", "Manager", sessions=("boss",))
B5 = org.Role("b5", "Builder B5", builder=True, sessions=("s-b5",))
B6 = org.Role("b6", "Builder B6", builder=True, sessions=("s-b6",))
ACME = org.Programme(
    code="acme",
    name="Acme",
    backlog="acme.md",
    idle_after_min=15,
    components=(org.Component("arm", "Arm", remotes=("acme/arm",)),),
    roles=(MANAGER, B5, B6),
)
CHART = org.Chart([ACME])
ROLES = {"boss": MANAGER, "s-b5": B5, "s-b6": B6}


def place(row: dict) -> org.Place:
    return org.Place(ACME, None, ROLES[row["name"]])


def row(name: str, status: str, minutes_ago: float) -> dict:
    return {"name": name, "status": status, "statusUpdatedAt": (NOW - minutes_ago * MIN) * 1000}


def claim(holder: str, issue: int, repo: str = "acme/arm") -> dict:
    return {"repo": repo, "issue": issue, "holder": holder, "files": []}


@pytest.fixture
def watch(tmp_path):
    clock = Clock()
    (tmp_path / "acme.md").write_text("- Mend the gripper, send the key to nobody #12\n", encoding="utf-8", newline="")
    return idle.RoleWatch(tmp_path, clock=clock, hour=lambda t: 12), clock, tmp_path


def b6_idle_b5_busy(idle_minutes: float = 16) -> list[dict]:
    return [row("boss", "busy", 1), row("s-b5", "busy", 1), row("s-b6", "idle", idle_minutes)]


def test_one_builder_idle_holding_nothing_with_a_free_item_tells_its_manager_once(watch):
    w, clock, _ = watch
    [flag] = w.look(CHART, b6_idle_b5_busy(), place, [claim("b5", 7)])
    assert flag.to_manager() == "Builder B6 idle 15 min, holding nothing; 1 free item waiting."
    assert "gripper" not in flag.to_manager() and "12" not in flag.to_manager()
    clock.now += MIN
    assert w.look(CHART, b6_idle_b5_busy(17), place, [claim("b5", 7)]) == []


def test_a_builder_holding_a_claim_is_not_told(watch):
    w, _, _ = watch
    assert w.look(CHART, b6_idle_b5_busy(), place, [claim("b6", 7)]) == []


def test_a_builder_named_on_a_taken_line_is_not_told(watch):
    w, _, state = watch
    (state / "acme.md").write_text(
        "- Mend the gripper #12\n- Paint the arm\n  b6: taken 10:15\n", encoding="utf-8", newline=""
    )
    assert w.look(CHART, b6_idle_b5_busy(), place, []) == []  # the gripper is free, but b6 holds the arm


def test_a_free_item_names_its_issue_only_on_its_own_line():
    text = "- Mend the gripper #12\n  b5: done, see #13\n- Paint arm#14\n- Oil it\n  note: #15\n- Fix acme/leg#16\n"
    assert idle.backlog.free(text) == [("arm", 14), (None, None), ("acme/leg", 16)]


@pytest.mark.parametrize("claimed", [claim("b5", 12), claim("b5", 12, repo="acme/arm")])
def test_an_item_whose_issue_another_role_has_claimed_is_not_free(watch, claimed):
    w, _, _ = watch
    assert w.look(CHART, b6_idle_b5_busy(), place, [claimed]) == []


def test_a_bare_issue_number_counts_as_claimed_in_any_repository_of_the_programme(tmp_path):
    two = org.Programme(
        code="acme",
        name="Acme",
        backlog="acme.md",
        idle_after_min=15,
        components=(
            org.Component("arm", "Arm", remotes=("acme/arm",)),
            org.Component("leg", "Leg", remotes=("acme/leg",)),
        ),
        roles=(MANAGER, B5, B6),
    )
    (tmp_path / "acme.md").write_text("- Mend the gripper #12\n", encoding="utf-8", newline="")
    w = idle.RoleWatch(tmp_path, clock=Clock(), hour=lambda t: 12)
    chart = org.Chart([two])
    assert (
        w.look(
            chart, b6_idle_b5_busy(), lambda d: org.Place(two, None, ROLES[d["name"]]), [claim("b5", 12, "acme/leg")]
        )
        == []
    )


def test_an_item_naming_an_issue_with_no_claim_counts_and_one_with_no_number_counts_by_its_marks(watch):
    w, _, state = watch
    text = "- Mend the gripper #12\n- Paint the arm\n- Oil the joint\n  done: 9:00\n"
    (state / "acme.md").write_text(text, encoding="utf-8", newline="")
    [flag] = w.look(CHART, b6_idle_b5_busy(), place, [claim("b5", 7)])
    assert flag.free == 2


def test_a_builder_waiting_on_a_prompt_is_not_told(watch):
    w, _, _ = watch
    rows = [row("boss", "busy", 1), row("s-b5", "busy", 1), row("s-b6", "waiting", 30)]
    assert w.look(CHART, rows, place, []) == []


def test_every_builder_idle_leaves_it_to_the_whole_programme_flag(watch):
    w, _, _ = watch
    rows = [row("boss", "busy", 1), row("s-b5", "idle", 20), row("s-b6", "idle", 20)]
    assert w.look(CHART, rows, place, []) == []


def test_a_builder_that_works_ends_the_episode_and_a_later_idle_starts_a_new_one(watch):
    w, clock, _ = watch
    assert len(w.look(CHART, b6_idle_b5_busy(), place, [])) == 1
    clock.now += MIN
    busy = [row("boss", "busy", 1), row("s-b5", "busy", 1), row("s-b6", "busy", 0)]
    assert w.look(CHART, busy, place, []) == []
    clock.now += 20 * MIN
    assert len(w.look(CHART, b6_idle_b5_busy(), place, [])) == 1


def test_claims_that_cannot_be_read_for_a_moment_keep_the_episode(watch):
    w, clock, _ = watch
    assert len(w.look(CHART, b6_idle_b5_busy(), place, [])) == 1
    clock.now += MIN
    assert w.look(CHART, b6_idle_b5_busy(), place, None) == []
    clock.now += MIN
    assert w.look(CHART, b6_idle_b5_busy(), place, []) == []  # still the same episode
    holding = idle.RoleWatch(w.state, clock=clock, hour=lambda t: 12)
    assert holding.look(CHART, b6_idle_b5_busy(), place, [claim("b6", 7)]) == []
    clock.now += MIN
    assert holding.look(CHART, b6_idle_b5_busy(), place, None) == []  # never read as holding nothing


def test_a_claim_held_by_a_name_the_org_file_does_not_know_tells_no_one(watch):
    w, _, _ = watch
    assert w.look(CHART, b6_idle_b5_busy(), place, [claim("claude-voice-builder-42", 7)]) == []
