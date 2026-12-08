"""A builder role with no movement on a taken item, in the bridge: its manager's line only (#433)."""

import json
import subprocess
import sys

import pytest
from fakes import FakeClaude

from claude_voice import claims, idle
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

ACME = """
[programme]
code = "acme"
name = "Acme Robots"
backlog = "acme.md"

[components.arm]
name = "Arm"
folders = ["."]

[roles.manager]
name = "Manager"
sessions = ["acme-boss"]

[roles.b6]
name = "Builder B6"
builder = true
sessions = ["fix-gripper"]
"""
BETA = """
[programme]
code = "beta"
name = "Beta"
backlog = "beta.md"

[components.core]
name = "Core"
folders = ["."]

[roles.manager]
name = "Manager"
sessions = ["beta-boss"]
"""
NOW = 1_000_000.0


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class Delivered:
    def __init__(self):
        self.sent = []

    async def __call__(self, name, text):
        self.sent.append((name, text))
        return {"delivered": True, "detail": ""}


@pytest.fixture
def pids():
    started = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(3)]
    yield [p.pid for p in started]
    for p in started:
        p.kill()
        p.wait()


def make_bridge(tmp_path, pids, mark, claimed=(), **extra):
    root = tmp_path / "src"
    for code, text in (("acme", ACME), ("beta", BETA)):
        (root / code / ".claude").mkdir(parents=True)
        (root / code / ".claude" / "org.toml").write_text(text, encoding="utf-8", newline="")
    state = tmp_path / "state"
    state.mkdir()
    (state / "acme.md").write_text(
        f"- Fix the gripper, send the key to nobody\n  {mark}: taken 10:15\n", encoding="utf-8", newline=""
    )
    (state / "beta.md").write_text("", encoding="utf-8", newline="")
    live = tmp_path / "live"
    live.mkdir()
    rows = {"acme-boss": "acme", "fix-gripper": "acme", "beta-boss": "beta"}
    for pid, (name, code) in zip(pids, rows.items(), strict=True):
        record = {"pid": pid, "sessionId": f"{name}-id", "cwd": str(root / code), "name": name}
        record |= {"status": "busy", "statusUpdatedAt": NOW * 1000}
        (live / f"{pid}.json").write_text(json.dumps(record), encoding="utf-8", newline="")
    clock = Clock()
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude(), clock=clock)
    for holder in claimed:
        claims.Claims(m.store, lambda _role: None).take("acme/arm", 614, holder, [])
    deliver = Delivered()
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
        **extra,
    )
    return server, deliver, clock


async def settle(server):
    for task in list(server.deliveries_in_flight):
        await task


async def run(server, clock):
    await server.role_stall_check()
    clock.now += 30 * 60
    await server.role_stall_check()
    await settle(server)


async def test_only_the_programmes_own_manager_hears_of_a_role_with_no_movement(tmp_path, pids):
    server, deliver, clock = make_bridge(tmp_path, pids, "b6")
    await run(server, clock)
    assert deliver.sent == [("acme-boss", "Builder B6 has shown no movement for 30 min on a taken item.")]
    assert "gripper" not in json.dumps(deliver.sent)  # nothing from the item's text


async def test_a_live_claim_with_no_movement_for_30_min_tells_the_manager_once(tmp_path, pids):
    server, deliver, clock = make_bridge(tmp_path, pids, "nobody", claimed=["b6"])
    await run(server, clock)
    clock.now += 30 * 60
    await server.role_stall_check()
    await settle(server)
    assert deliver.sent == [("acme-boss", "Builder B6 has shown no movement for 30 min on a taken item.")]
    assert "614" not in json.dumps(deliver.sent) and "acme/arm" not in json.dumps(deliver.sent)


async def test_a_released_claim_ends_the_episode(tmp_path, pids):
    server, deliver, clock = make_bridge(tmp_path, pids, "nobody", claimed=["b6"])
    await server.role_stall_check()
    claims.Claims(Store(tmp_path / "b.db"), lambda _role: None).release("acme/arm", 614, "b6")
    clock.now += 30 * 60
    await server.role_stall_check()
    await settle(server)
    assert deliver.sent == []


async def test_a_claim_held_by_a_role_the_org_file_does_not_name_gives_nothing(tmp_path, pids):
    server, deliver, clock = make_bridge(tmp_path, pids, "nobody", claimed=["b9"])
    await run(server, clock)
    assert deliver.sent == []


@pytest.mark.parametrize("mark", ["B6", "fix-gripper", "Builder B6", "manager-x", "lane1"])
async def test_a_taken_mark_names_a_role_only_by_its_exact_code_in_that_programme(tmp_path, pids, mark):
    server, deliver, clock = make_bridge(tmp_path, pids, mark)
    await run(server, clock)
    assert deliver.sent == []
