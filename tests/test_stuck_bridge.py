"""A session that can't ask, stuck, in the bridge: the voice's news and the peers' line (#414)."""

import json
import subprocess
import sys

import pytest
from fakes import FakeClaude
from mcp.client import Client

from claude_voice import config, stuck
from claude_voice.presence import Desktop, Presence
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

ORG = """
[programme]
code = "acme"
name = "Acme Robots"

[components.arm]
name = "Arm"
folders = ["."]

[roles.manager]
name = "Manager"
sessions = ["acme-boss"]

[roles.builder]
name = "Builder"
sessions = ["fix-gripper", "fix-wrist"]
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


def make_bridge(tmp_path, pids, mode='permission_mode = "dontAsk"', launch=("fix-gripper-id", 1), away=False, **extra):
    root = tmp_path / "src"
    (root / "acme" / ".claude").mkdir(parents=True)
    (root / "acme" / ".claude" / "org.toml").write_text(ORG, encoding="utf-8", newline="")
    live = tmp_path / "live"
    live.mkdir()
    states = {"acme-boss": "idle", "fix-gripper": "waiting", "fix-wrist": "busy"}
    for pid, (name, status) in zip(pids, states.items(), strict=True):
        record = {"pid": pid, "sessionId": f"{name}-id", "cwd": str(root / "acme"), "name": name}
        record |= {"status": status, "statusUpdatedAt": NOW * 1000}
        (live / f"{pid}.json").write_text(json.dumps(record), encoding="utf-8", newline="")
    table = tmp_path / "roles.toml"
    table.write_text(f"[roles.gripper]\nfolder = '{root / 'acme'}'\n{mode}\n", encoding="utf-8", newline="")
    clock = Clock()
    store = Store(tmp_path / "b.db")
    store.set_setting("role:gripper", {"id": launch[0], "pid": pids[launch[1]], "started": "1"})
    m = SessionManager(store, project_root=root, client_factory=FakeClaude(), clock=clock)
    deliver = Delivered()
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        read_transcript=lambda s, d: [],
        deliver=deliver,
        org_folders=[],
        roles_file=table,
        projects_dir=tmp_path / "projects",
        presence=Presence(desktop=lambda: Desktop(locked=away, idle_seconds=None if away else 0)),
        stuck_watch=stuck.Watch(stuck.Limits(), clock=clock),
        manager_delivery_seconds=0.05,
        proof=True,
        **extra,
    )
    return server, deliver, clock


async def news(server, cursor):
    async with Client(server) as c:
        return (await c.call_tool("whats_new", {"cursor": cursor})).structured_content


async def cursor_now(server):
    async with Client(server) as c:
        return (await c.call_tool("whats_new", {})).structured_content["cursor"]


async def settle(server):
    for task in list(server.deliveries_in_flight):
        await task


async def test_a_launched_session_that_cannot_ask_and_waits_is_news_and_its_peers_are_told(tmp_path, pids):
    server, deliver, clock = make_bridge(tmp_path, pids)
    cursor = await cursor_now(server)
    await server.stuck_check()
    clock.now += 91
    await server.stuck_check()
    await settle(server)
    said = [e["text"] for e in (await news(server, cursor))["events"] if e["kind"] == "stuck"]
    assert said == ["gripper can't ask, but asks a question, and is stuck."]
    # the other running sessions of its programme, never the stuck one itself
    assert sorted(deliver.sent) == [
        ("acme-boss", "gripper is stuck; don't wait on it."),
        ("fix-wrist", "gripper is stuck; don't wait on it."),
    ]
    clock.now += 300
    await server.stuck_check()
    await settle(server)
    assert len(deliver.sent) == 2  # said once per spell


@pytest.mark.parametrize("away", [False, True])
async def test_a_stuck_session_that_is_quiet_reaches_the_voice_only_while_the_owner_is_away(tmp_path, pids, away):
    server, deliver, clock = make_bridge(tmp_path, pids, launch=("fix-wrist-id", 2), away=away)
    cursor = await cursor_now(server)
    await server.stuck_check()
    clock.now += 10 * 60
    await server.stuck_check()
    await settle(server)
    said = [e["text"] for e in (await news(server, cursor))["events"] if e["kind"] == "stuck"]
    quiet = "gripper is stuck: busy 10 minutes with nothing new in its conversation."
    assert said == ([quiet] if away else [])
    assert ("acme-boss", "gripper is stuck; don't wait on it.") in deliver.sent  # the peers hear it either way


async def test_with_roles_off_a_stuck_session_tells_no_peer(tmp_path, pids):
    """With roles off no role is launched, so no session is watched: no peer and no manager
    hears a stuck line, though [stuck] is on (ADR-CV-029, point 2)."""
    file = tmp_path / "config.toml"
    file.write_text('[stuck]\nenabled = true\n\n[features]\noff = ["roles"]\n', encoding="utf-8", newline="")
    server, deliver, clock = make_bridge(tmp_path, pids, repo_config=config.load(file, env={"HOME": str(tmp_path)}))
    await server.stuck_check()
    clock.now += 91
    await server.stuck_check()
    await settle(server)
    assert deliver.sent == []  # the control is the first test above, with roles on


async def test_only_a_session_launched_from_a_role_that_never_asks_is_watched_for_being_stuck(tmp_path, pids):
    server, deliver, clock = make_bridge(tmp_path, pids, mode="")
    cursor = await cursor_now(server)
    await server.stuck_check()
    clock.now += 600
    await server.stuck_check()
    await settle(server)
    assert [e for e in (await news(server, cursor))["events"] if e["kind"] == "stuck"] == []
    assert deliver.sent == []
