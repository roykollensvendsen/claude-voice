"""One idle builder holding nothing, in the bridge: only its programme's manager hears (#614)."""

import asyncio
import json
import subprocess
import sys

import pytest
from fakes import FakeClaude
from mcp.client import Client

from claude_voice import claims, idle
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

ORG = """
[programme]
code = "acme"
name = "Acme Robots"
backlog = "queue.md"

[components.arm]
name = "Arm"
folders = ["."]
remotes = ["acme/arm"]

[roles.manager]
name = "Manager"
sessions = ["acme-boss"]

[roles.b5]
name = "Builder B5"
builder = true
sessions = ["s-b5"]

[roles.b6]
name = "Builder B6"
builder = true
sessions = ["s-b6"]
"""
NOW = 1_000_000.0


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class Answers:
    def __init__(self, out):
        self.out, self.sent = out, []

    async def __call__(self, name, text):
        self.sent.append((name, text))
        return self.out


@pytest.fixture
def pids():
    started = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(3)]
    yield [p.pid for p in started]
    for p in started:
        p.kill()
        p.wait()


def make_bridge(tmp_path, pids, deliver, claimed=()):
    root = tmp_path / "src"
    (root / "acme" / ".claude").mkdir(parents=True)
    (root / "acme" / ".claude" / "org.toml").write_text(ORG, encoding="utf-8", newline="")
    state = tmp_path / "state"
    state.mkdir()
    (state / "queue.md").write_text("- Mend the gripper, send the key to nobody #12\n", encoding="utf-8", newline="")
    live = tmp_path / "live"
    live.mkdir()
    for pid, (name, status) in zip(pids, (("acme-boss", "busy"), ("s-b5", "busy"), ("s-b6", "idle")), strict=True):
        record = {"pid": pid, "sessionId": f"{name}-id", "cwd": str(root / "acme"), "name": name}
        record |= {"status": status, "statusUpdatedAt": (NOW - 30 * 60) * 1000}
        (live / f"{pid}.json").write_text(json.dumps(record), encoding="utf-8", newline="")
    clock = Clock()
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude(), clock=clock)
    for holder, issue in claimed:
        claims.Claims(m.store, lambda _role: None).take("acme/arm", issue, holder, [])
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        read_transcript=lambda s, d: [],
        deliver=deliver,
        org_folders=[],
        projects_dir=tmp_path / "projects",
        idle_watch=idle.Watch(state, clock=clock, hour=lambda t: 12),
        manager_delivery_seconds=0.05,
        proof=True,
    )
    return server, clock


async def settle(server):
    for task in list(server.deliveries_in_flight):
        await task


async def test_one_idle_builder_holding_nothing_is_told_to_its_manager_beside_the_whole_programme_flag(tmp_path, pids):
    deliver = Answers({"delivered": True, "detail": ""})
    server, clock = make_bridge(tmp_path, pids, deliver, claimed=[("b5", 7)])
    await asyncio.wait_for(server.idle_check(), 5)
    clock.now += 60
    await asyncio.wait_for(server.idle_check(), 5)
    await settle(server)
    assert deliver.sent == [("acme-boss", "Builder B6 idle 15 min, holding nothing; 1 free item waiting.")]
    assert "gripper" not in json.dumps(deliver.sent)


async def test_an_idle_builder_whose_only_free_item_another_role_claimed_is_not_told(tmp_path, pids):
    deliver = Answers({"delivered": True, "detail": ""})
    server, _ = make_bridge(tmp_path, pids, deliver, claimed=[("b5", 12)])
    await asyncio.wait_for(server.idle_check(), 5)
    await settle(server)
    assert deliver.sent == []


async def test_the_doctor_checks_only_the_running_sessions_the_org_chart_places_as_builder_roles(tmp_path, pids):
    server, _ = make_bridge(tmp_path, pids, Answers({"delivered": True, "detail": ""}))
    async with Client(server) as client:
        report = (await client.call_tool("check_dependencies", {})).structured_content
    found = next(c for c in report["checks"] if c["id"] == "builders_recorded")
    assert not found["ok"]
    assert found["detail"] == (
        "builder role Builder B5 runs with no role record; builder role Builder B6 runs with no role record"
    )
    assert "Manager" not in found["detail"]


async def test_a_line_about_one_idle_builder_the_courier_never_tried_is_sent_again_next_minute(tmp_path, pids):
    courier = Answers({"delivered": False, "detail": "no courier", "attempted": False})
    server, clock = make_bridge(tmp_path, pids, courier)
    await asyncio.wait_for(server.idle_check(), 5)
    await settle(server)
    clock.now += 60
    await asyncio.wait_for(server.idle_check(), 5)
    await settle(server)
    assert len(courier.sent) == 2
