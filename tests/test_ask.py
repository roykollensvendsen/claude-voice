"""Asking a session that is open elsewhere, and reading its answer as it comes."""

import asyncio
import json
import os

import pytest
from fakes import FakeClaude
from mcp.client import Client
from test_live import msg

from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

PID = os.getpid()


@pytest.fixture
def root(tmp_path):
    (tmp_path / "src" / "billing").mkdir(parents=True)
    return tmp_path / "src"


class Target:
    """A running session: its registry file and its growing transcript."""

    def __init__(self, live, cwd, name="billing-ab", status="idle"):
        self.file = live / f"{PID}.json"
        self.name, self.cwd = name, cwd
        self.transcript = [
            msg("user", "earlier question"),
            msg("assistant", [{"type": "text", "text": "earlier answer"}]),
        ]
        self.set(status)

    def set(self, status):
        self.file.write_text(
            json.dumps({"pid": PID, "sessionId": "sid-1", "cwd": self.cwd, "name": self.name, "status": status}),
            encoding="utf-8",
            newline="",
        )

    def says(self, text):
        self.transcript.append(msg("assistant", [{"type": "text", "text": text}]))


def bridge(tmp_path, root, live, target, deliver, receive_seconds=15.0):
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    return build_server(
        m,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        deliver=deliver,
        read_transcript=lambda sid, directory: list(target.transcript),
        poll_seconds=0.01,
        receive_seconds=receive_seconds,
        projects_dir=tmp_path / "projects",
    )


def continued(tmp_path, cwd, sid, new_sid):
    """Write the raw transcript of a conversation that Claude Code continued elsewhere."""
    from claude_agent_sdk import project_key_for_directory

    path = tmp_path / "projects" / project_key_for_directory(cwd) / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "last words"}]}},
        {"type": "continued-in", "sessionId": sid, "continuedInSessionId": new_sid},
    ]
    path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8", newline="")


@pytest.fixture
def live(tmp_path):
    d = tmp_path / "live"
    d.mkdir()
    return d


async def call(client, name, **args):
    res = await client.call_tool(name, args)
    assert not res.is_error, res.content
    return res.structured_content


async def test_ask_waits_for_the_session_to_answer_and_returns_only_the_new_reply(tmp_path, root, live):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        async def work():
            await asyncio.sleep(0.05)
            target.set("busy")
            target.transcript.append(msg("user", text))
            target.says("Looking.")
            await asyncio.sleep(0.05)
            target.says("The export is fixed.")
            target.set("idle")

        asyncio.get_running_loop().create_task(work())
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="Is the export fixed?", wait_seconds=5)
    assert out["status"] == "answered"
    assert out["session_ended"] is False
    assert out["reply"] == "The export is fixed."
    assert [t["text"] for t in out["turns"]] == ["Looking.", "The export is fixed."]


async def test_a_session_still_working_when_the_wait_ends_gives_a_cursor(tmp_path, root, live):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        target.set("busy")
        target.says("Starting on it.")
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="go", wait_seconds=0.2)
        assert out["status"] == "still_working"
        assert out["reply"] == "Starting on it."
        target.says("Done now.")
        later = await call(c, "read_session_output", session="billing-ab", after=out["next_after"])
    assert [t["text"] for t in later["turns"]] == ["Done now."]
    assert later["next_after"] == out["next_after"] + 1


async def test_a_session_that_exits_during_the_wait_is_reported_at_once(tmp_path, root, live):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        target.set("busy")
        target.file.unlink()
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="go", wait_seconds=5)
    assert out["status"] == "session_ended"
    assert out["session_ended"] is True


async def test_couriers_cannot_be_asked_or_messaged(tmp_path, root, live):
    target = Target(live, str(root / "billing"), name="claude-voice-msg-ab12-cd")

    async def deliver(name, text):
        raise AssertionError("must not deliver")

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        asked = await c.call_tool("ask_active_session", {"session": "claude-voice-msg-ab12-cd", "message": "hi"})
        sent = await c.call_tool("message_active_session", {"session": "claude-voice-msg-ab12-cd", "message": "hi"})
    assert asked.is_error and sent.is_error


async def test_read_session_output_numbers_turns_so_a_reader_can_continue(tmp_path, root, live):
    target = Target(live, str(root / "billing"))
    async with Client(bridge(tmp_path, root, live, target, None)) as c:
        first = await call(c, "read_session_output", session="billing-ab")
    assert [t["index"] for t in first["turns"]] == [0, 1]
    assert first["next_after"] == 1


async def test_a_reply_too_quick_to_be_seen_busy_still_counts_as_answered(tmp_path, root, live):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        target.says("pong")  # the whole turn happened between two looks at the registry
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="ping", wait_seconds=5)
    assert out["status"] == "answered"
    assert out["reply"] == "pong"


async def test_an_idle_session_with_no_reply_yet_is_waited_for(tmp_path, root, live):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        async def later():
            await asyncio.sleep(0.1)
            target.says("late pong")

        asyncio.get_running_loop().create_task(later())
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="ping", wait_seconds=5)
    assert out["status"] == "answered"
    assert out["reply"] == "late pong"


async def test_a_message_that_never_arrives_is_reported_instead_of_waited_out(tmp_path, root, live):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        return {"delivered": True, "detail": "DELIVERED"}  # handed over, but never shows up

    async with Client(bridge(tmp_path, root, live, target, deliver, receive_seconds=0.1)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="hello?", wait_seconds=30)
    assert out["status"] == "not_received"


async def test_a_session_continued_elsewhere_is_shown_as_moved_and_not_asked(tmp_path, root, live):
    target = Target(live, str(root / "billing"))  # sid-1
    continued(tmp_path, str(root / "billing"), "sid-1", "sid-2")

    async def deliver(name, text):
        raise AssertionError("a moved session must not be messaged")

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        listed = await call(c, "list_active_sessions")
        asked = await call(c, "ask_active_session", session="billing-ab", message="hi")
        sent = await call(c, "message_active_session", session="billing-ab", message="hi")
    row = listed["sessions"][0]
    assert row["status"] == "moved" and row["moved_to"] == {"id": "sid-2", "name": None}
    assert asked["status"] == "moved" and asked["moved_to"]["id"] == "sid-2"
    assert sent["status"] == "moved" and sent["delivered"] is False


async def test_the_recap_says_where_a_session_continued_elsewhere_went(tmp_path, root, live):
    target = Target(live, str(root / "billing"))  # sid-1
    continued(tmp_path, str(root / "billing"), "sid-1", "sid-2")

    async def deliver(name, text):
        raise AssertionError("a recap messages no session")

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        recap = await call(c, "fleet_recap")
    moved = next(s for s in recap["sessions"] if s["id"] == "sid-1")
    assert (moved["doing"], moved["moved_to"]["id"]) == ("flyttet til another session", "sid-2")


async def test_a_closed_bridge_record_never_stands_in_for_a_session_running_now(tmp_path, root, live):
    target = Target(live, str(root / "billing"))  # sid-1, running in a terminal
    old = Store(tmp_path / "b.db").create_session(str(root / "billing"), label="billing-ab")
    Store(tmp_path / "b.db").update_session(old["id"], claude_session_id="sid-1", status="closed")

    async def deliver(name, text):
        raise AssertionError("a recap messages no session")

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        asked = await c.call_tool("session_recap", {"session_id": "sid-1"})
        by_own_id = await call(c, "session_recap", session_id=old["id"])
    assert asked.is_error and "running on this machine" in asked.content[0].text
    assert by_own_id["status"] == "closed"  # the closed record is still there by its own id


async def test_the_reply_is_only_what_follows_our_message_and_only_its_last_words(tmp_path, root, live):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        target.set("busy")
        target.says("Still busy with the export work: | a | table |")  # other work, before our turn
        target.transcript.append(msg("user", f"Another session sent a message:\n{text}"))
        target.says("Let me check.")
        target.says("I am fixing the export.")
        target.set("idle")
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="What are you doing?", wait_seconds=5)
    assert out["status"] == "answered"
    assert out["reply"] == "I am fixing the export."
    assert [t["text"] for t in out["turns"]] == ["Let me check.", "I am fixing the export."]


async def test_while_still_working_the_cursor_points_at_our_own_message(tmp_path, root, live):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        target.set("busy")
        target.says("unrelated earlier work")
        target.transcript.append(msg("user", text))
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="status?", wait_seconds=0.2)
        assert out["status"] == "still_working"
        assert out["reply"] == ""
        target.says("All good.")
        later = await call(c, "read_session_output", session="billing-ab", after=out["next_after"])
    assert [t["text"] for t in later["turns"]] == ["All good."]


async def test_without_our_message_in_view_only_the_last_words_are_returned(tmp_path, root, live):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):  # queued inside a busy turn: no separate user turn shows
        target.set("busy")
        target.says("long unrelated work log")
        target.says("Short answer.")
        target.set("idle")
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="hi", wait_seconds=5)
    assert out["reply"] == "Short answer."


async def test_a_busy_session_is_answered_by_its_first_words_after_our_message(tmp_path, root, live):
    target = Target(live, str(root / "billing"), status="busy")  # someone is working with it right now

    async def deliver(name, text):
        target.says("unrelated work in progress")
        target.transcript.append(msg("user", f"Another Claude session sent a message:\n{text}"))
        target.says("The folder is billing.")
        target.says("Back to the refactoring: | a | table |")
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="Which folder?", wait_seconds=5)
    assert out["status"] == "answered"  # without waiting for the session to go idle
    assert out["reply"] == "The folder is billing."


def open_question(tmp_path, cwd, sid, answered=False):
    """Write a raw transcript whose last act is a multiple-choice question to the user."""
    from claude_agent_sdk import project_key_for_directory

    ask = {
        "type": "tool_use",
        "id": "toolu_q1",
        "name": "AskUserQuestion",
        "input": {
            "questions": [
                {
                    "question": "Skal jeg kjøre en gjennomgang først?",
                    "header": "Gjennomgang",
                    "multiSelect": False,
                    "options": [{"label": "Ja", "description": "..."}, {"label": "Nei", "description": "..."}],
                }
            ]
        },
    }
    lines = [{"type": "assistant", "message": {"content": [ask]}}]
    if answered:
        result = {"type": "tool_result", "tool_use_id": "toolu_q1", "content": "answered"}
        lines.append({"type": "user", "message": {"content": [result]}})
    path = tmp_path / "projects" / project_key_for_directory(cwd) / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8", newline="")


async def test_a_session_waiting_on_a_question_is_not_sent_anything_and_the_question_comes_back(tmp_path, root, live):
    target = Target(live, str(root / "billing"), status="waiting")
    open_question(tmp_path, str(root / "billing"), "sid-1")

    async def deliver(name, text):
        raise AssertionError("a message would only queue behind the open question")

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="ja")
        listed = await call(c, "list_active_sessions")
    assert out["status"] == "needs_choice"
    assert out["question"] == {"text": "Skal jeg kjøre en gjennomgang først?", "options": ["Ja", "Nei"]}
    assert listed["sessions"][0]["question"]["options"] == ["Ja", "Nei"]


async def test_a_session_waiting_on_something_else_reports_needs_input(tmp_path, root, live):
    target = Target(live, str(root / "billing"), status="waiting")
    open_question(tmp_path, str(root / "billing"), "sid-1", answered=True)  # no open question

    async def deliver(name, text):
        raise AssertionError("must not deliver while it waits for its user")

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="hi")
    assert out["status"] == "needs_input"
    assert out.get("question") is None


async def test_a_question_opened_while_answering_us_is_reported(tmp_path, root, live):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        target.set("busy")
        target.transcript.append(msg("user", text))
        open_question(tmp_path, str(root / "billing"), "sid-1")
        target.set("waiting")
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        out = await call(c, "ask_active_session", session="billing-ab", message="review it?", wait_seconds=5)
    assert out["status"] == "needs_choice"
    assert out["question"]["text"] == "Skal jeg kjøre en gjennomgang først?"


# -- saying when a turn was cut, and paging through it ------------------------------------------


async def test_each_turn_says_whether_it_was_cut_and_how_long_it_is(tmp_path, root, live):
    target = Target(live, str(root / "billing"))
    target.says("word " * 200)  # 1000 characters
    target.says("Done.")  # the finished turn's last reply, which comes back whole
    async with Client(bridge(tmp_path, root, live, target, None)) as c:
        out = await call(c, "read_session_output", session="billing-ab", max_chars=100)
    long, short = out["turns"][-2], out["turns"][0]
    assert long["cut"] is True and long["length"] == 1000 and len(long["text"]) <= 100
    assert short["cut"] is False and short["length"] == len("earlier question")


async def test_one_long_turn_can_be_read_page_by_page(tmp_path, root, live):
    target = Target(live, str(root / "billing"))
    body = "".join(f"sentence {i:03d}. " for i in range(60))  # 900 characters
    target.says(body)
    async with Client(bridge(tmp_path, root, live, target, None)) as c:
        pages, offset = [], 0
        while True:
            page = await call(c, "read_session_output", session="billing-ab", turn=2, offset=offset, max_chars=400)
            pages.append(page["text"])
            if not page["has_more"]:
                break
            offset = page["next_offset"]
    assert "".join(pages) == body
    assert page["turn"] == 2 and page["length"] == len(body)
    assert len(pages) == 3


async def test_asking_for_a_turn_that_does_not_exist_is_a_clear_error(tmp_path, root, live):
    target = Target(live, str(root / "billing"))
    async with Client(bridge(tmp_path, root, live, target, None)) as c:
        res = await c.call_tool("read_session_output", {"session": "billing-ab", "turn": 99})
    assert res.is_error and "no turn 99" in res.content[0].text.lower()


async def test_a_reply_is_final_only_once_the_turn_has_ended(tmp_path, root, live):
    # Seen live: the whole answer was written, the turn not yet closed at the cap, and
    # the relay could not tell a finished reply from a partial one.
    target = Target(live, str(root / "billing"))
    closes = []

    async def deliver(name, text):
        target.set("busy")
        target.transcript.append(msg("user", text))
        target.says("Here is the whole answer.")
        if closes:
            target.set("idle")
        return {"delivered": True, "detail": "DELIVERED"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        so_far = await call(c, "ask_active_session", session="billing-ab", message="go", wait_seconds=0.2)
        closes.append(True)
        done = await call(c, "ask_active_session", session="billing-ab", message="again", wait_seconds=5)
    assert so_far["status"] == "still_working"
    assert so_far["reply"] == "Here is the whole answer."
    assert so_far["reply_final"] is False
    assert done["status"] == "answered"
    assert done["reply_final"] is True


async def test_a_wait_never_runs_past_the_callers_time_budget(tmp_path, root, live):
    """Asked to wait a minute, the bridge still answers within the client's budget, saying it works on."""
    import time

    from claude_voice import config

    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        target.set("busy")
        return {"delivered": True, "detail": "DELIVERED"}

    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    repos = config.Config(
        config.Repos(), config.Paths(None, None, None, None), None, budgets=config.Budgets({"default": 0.5})
    )
    server = build_server(
        m,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        deliver=deliver,
        read_transcript=lambda sid, directory: list(target.transcript),
        poll_seconds=0.01,
        projects_dir=tmp_path / "projects",
        repo_config=repos,
    )
    async with Client(server) as c:
        started = time.monotonic()
        out = await call(c, "ask_active_session", session="billing-ab", message="go", wait_seconds=60)
    assert out["status"] == "still_working" and time.monotonic() - started < 5


async def test_a_message_that_cannot_be_delivered_is_a_clear_error(tmp_path, root, live):
    target = Target(live, str(root / "billing"))

    async def deliver(name, text):
        return {"delivered": False, "detail": "socket gone"}

    async with Client(bridge(tmp_path, root, live, target, deliver)) as c:
        res = await c.call_tool("ask_active_session", {"session": "billing-ab", "message": "go", "wait_seconds": 1})
    assert res.is_error and "Could not deliver: socket gone" in str(res.content)
