"""One real pass of the bridge's watch loop for each background watch, with no step failing.

The watch loop runs each step inside `background_step`, which catches every Exception and
only logs it. So a watch that lost a name it needs would fail quietly, every few seconds.
Each test here runs the loop until the watch's effect shows, then checks that no step
logged a failure. They guard the moves that take each watch out of build_server.
"""

import asyncio
import json
import logging

from claude_agent_sdk import project_key_for_directory
from fakes import FakeClaude
from mcp.client import Client
from test_fleet import running, says, transcript, world  # noqa: F401  (fixtures)
from test_idle_bridge import bridge_with  # noqa: F401  (fixture)
from test_stalled_bridge import LINE as STALLED_LINE
from test_stalled_bridge import make_bridge as stalled_bridge
from test_state import slow_looks
from test_temp_disk_managers import Delivered, pids  # noqa: F401  (fixture)
from test_temp_disk_managers import bridge as temp_disk_bridge

from claude_voice import api, server
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

FAILED = "background step"
TICK = 0.05  # seconds between two looks at whether the watch got there


async def one_pass(bridge, caplog, until, seconds=10.0):
    """Run the bridge's watch loop until `until()` holds, then check no background step failed."""
    caplog.set_level(logging.WARNING, logger="claude_voice")  # a warning is always caught
    async with Client(bridge):  # the server's lifespan starts the watch loop
        for _ in range(round(seconds / TICK)):
            if until():
                break
            await asyncio.sleep(TICK)
    assert until(), "the watch never got there"
    assert FAILED not in caplog.text, caplog.text


def test_a_failed_background_step_is_logged_as_a_warning(caplog):
    """The check above rests on this: a step that raises leaves a WARNING naming it."""
    caplog.set_level(logging.WARNING, logger="claude_voice")
    with server.background_step("look", {}):
        raise NameError("check")
    warned = [r for r in caplog.records if FAILED in r.getMessage()]
    assert [r.levelno for r in warned] == [logging.WARNING]


async def test_one_watch_pass_announces_a_session_that_wrote_a_new_turn(world, monkeypatch, caplog):  # noqa: F811
    second_look = slow_looks(monkeypatch, seconds=0.1)
    running(world, "billing-ab", "billing", "s1", status="busy")
    transcript(world, "billing", "s1", [says("on it")])
    m = SessionManager(Store(world / "b.db"), project_root=world / "home", client_factory=FakeClaude())
    bridge = build_server(
        m, conversations=lambda **k: [], live_dir=world / "live", projects_dir=world / "projects", watch_interval=0.05
    )
    path = world / "projects" / project_key_for_directory(world / "home" / "billing") / "s1.jsonl"
    seen, written = [], []

    def announced():
        # A turn is only news once a look has seen the conversation's size before it.
        if second_look.is_set() and not written:
            turn = {"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}}
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(turn) + "\n")
            written.append(True)
        while not events.empty():
            seen.append(events.get_nowait())
        return any(name == "output" and data["session"] == "s1" and data["index"] == 1 for name, data in seen)

    with api.HUB.subscribe() as events:
        await one_pass(bridge, caplog, announced)


async def test_one_watch_pass_tells_each_manager_its_share_of_a_full_temporary_disk(tmp_path, pids, caplog):  # noqa: F811
    deliver = Delivered()
    bridge = temp_disk_bridge(tmp_path, pids, 92, deliver, watch_interval=0.05)
    disk_lines = lambda: [name for name, text in deliver.sent if "92 %" in text]  # noqa: E731
    await one_pass(bridge, caplog, lambda: bool(disk_lines()))
    assert disk_lines() == ["acme-boss"], deliver.sent


async def test_one_watch_pass_tells_the_manager_that_every_builder_sits_idle(bridge_with, caplog):  # noqa: F811
    deliver = Delivered()
    bridge, _ = bridge_with(deliver, watch_interval=0.05)
    idle_lines = lambda: [name for name, text in deliver.sent if "All builders" in text]  # noqa: E731
    await one_pass(bridge, caplog, lambda: bool(idle_lines()))
    assert idle_lines() == ["acme-boss"], deliver.sent


async def test_one_watch_pass_tells_the_manager_of_a_question_left_waiting(tmp_path, pids, caplog):  # noqa: F811
    deliver = Delivered()
    bridge, *_ = stalled_bridge(tmp_path, pids, deliver, watch_interval=0.05)
    await one_pass(bridge, caplog, lambda: bool(deliver.sent))
    assert deliver.sent == [("acme-boss", STALLED_LINE)]
    async with Client(bridge) as c:
        news = (await c.call_tool("whats_new", {"cursor": "b0.f0"})).structured_content["events"]  # from the start
    assert [e["text"] for e in news if e["kind"] == "stalled_prompt"] == [STALLED_LINE]
