"""The voice hears once when sessions a crash took are running again (#627)."""

from dataclasses import replace

from claude_voice import roster


def row(role, state, conversation=None, organisation="acme"):
    return roster.Row(organisation, role, "/w", conversation or f"id-{role}", "", "t", state=state)


def test_sessions_lost_and_running_again_are_news_in_one_line():
    before = [row("shop", "lost"), row("boss", "lost"), row("store", "lost")]
    after = [replace(before[0], state="running"), replace(before[1], state="running"), before[2]]
    assert roster.came_back(before, after) == "2 sessions are back after the crash: boss, shop."


def test_one_session_back_is_said_in_the_singular():
    before = [row("shop", "lost")]
    assert roster.came_back(before, [replace(before[0], state="running")]) == "1 session is back after the crash: shop."


def test_a_lost_session_seen_running_again_is_news_once():
    before = [row("shop", "lost")]
    after = [replace(before[0], state="running")]
    assert roster.came_back(after, after) == ""


def test_a_session_that_ended_on_purpose_and_starts_again_is_not_crash_news():
    before = [row("shop", "ended")]
    assert roster.came_back(before, [replace(before[0], state="running")]) == ""


def test_a_lost_role_running_another_conversation_is_not_said_to_be_back():
    before = [row("shop", "lost")]
    assert roster.came_back(before, [row("shop", "running", conversation="id-new")]) == ""


def test_the_same_role_name_in_another_organisation_is_not_mistaken_for_it():
    before = [row("shop", "lost", organisation="acme")]
    assert roster.came_back(before, [row("shop", "running", organisation="other")]) == ""
