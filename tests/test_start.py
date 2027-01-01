"""Starting a background Claude Code session that the voice can talk to at once."""

import json

import pytest
from fakes import FakeClaude
from live_files import live_session, session_pid
from mcp.client import Client

from claude_voice import config
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


class Starter:
    """Stands in for `claude --bg`: records the call and registers the session like Claude Code does."""

    def __init__(self, live, register=True):
        self.live = live
        self.register = register
        self.calls = []

    async def __call__(self, cwd, name, **how):
        self.calls.append((cwd, name))
        if self.register:
            record = {"pid": session_pid(self.live, name), "sessionId": f"sid-{name}", "cwd": cwd, "name": name}
            live_session(self.live, {**record, "kind": "bg", "status": "idle"})


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "home"
    (root / "billing").mkdir(parents=True)
    live = tmp_path / "live"
    live.mkdir()
    return root, live


def bridge(tmp_path, world, starter):
    root, live = world
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    return build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=starter,
        start_seconds=1.0,
        find_program=lambda n: None,
    )


async def test_a_started_session_runs_in_the_background_and_is_listed_at_once(tmp_path, world):
    starter = Starter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = (await c.call_tool("start_active_session", {"project": "billing", "name": "invoices"})).structured_content
        listed = (await c.call_tool("list_active_sessions", {})).structured_content
    assert out["started_in"] == "background" and out["note"].startswith("No terminal")
    assert {k: out[k] for k in ("name", "claude_session_id", "project", "status")} == {
        "name": "invoices",
        "claude_session_id": "sid-invoices",
        "project": "billing",
        "status": "idle",
    }
    assert starter.calls == [(str(world[0] / "billing"), "invoices")]
    assert "invoices" in {r["name"] for r in listed["sessions"]}


class RemoteStarter(Starter):
    """Registers the session as on Remote Control, with the id Claude Code records for it."""

    async def __call__(self, cwd, name, **how):
        self.calls.append((cwd, name))
        record = {"pid": session_pid(self.live, name), "sessionId": f"sid-{name}", "cwd": cwd, "name": name}
        live_session(self.live, {**record, "kind": "bg", "status": "idle", "bridgeSessionId": "session_01AbCdEf"})


def remote_bridge(tmp_path, world):
    root, live = world
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    empty = config.Config(config.Repos(), config.Paths(None, None, None, None), None)
    return build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        repo_config=empty,
        start_background=RemoteStarter(live),
        start_seconds=1.0,
        find_program=lambda n: None,
    )


async def test_a_started_session_carries_its_app_link(tmp_path, world):
    async with Client(remote_bridge(tmp_path, world)) as c:
        out = (await c.call_tool("start_active_session", {"project": "billing", "name": "inv"})).structured_content
        again = (await c.call_tool("start_active_session", {"project": "billing", "name": "inv"})).structured_content
    assert out["app_url"] == "https://claude.ai/code/session_01AbCdEf"
    assert again["already_running"] and again["app_url"] == out["app_url"]


async def test_a_listed_session_carries_its_app_link(tmp_path, world):
    async with Client(remote_bridge(tmp_path, world)) as c:
        await c.call_tool("start_active_session", {"project": "billing", "name": "inv"})
        listed = (await c.call_tool("list_active_sessions", {})).structured_content["sessions"]
    assert [r["app_url"] for r in listed] == ["https://claude.ai/code/session_01AbCdEf"]


async def test_without_a_name_one_is_made_from_the_project_and_never_clashes(tmp_path, world):
    starter = Starter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        first = (await c.call_tool("start_active_session", {"project": "billing"})).structured_content
        second = (await c.call_tool("start_active_session", {"project": "billing"})).structured_content
    assert first["name"].startswith("billing-") and second["name"].startswith("billing-")
    assert second["name"] != first["name"]  # no name given: a new session each time


async def test_a_folder_outside_the_root_is_refused(tmp_path, world):
    async with Client(bridge(tmp_path, world, Starter(world[1]))) as c:
        bad = await c.call_tool("start_active_session", {"project": "/etc"})
    assert bad.is_error and "under" in bad.content[0].text


async def test_a_session_that_never_appears_is_reported_not_promised(tmp_path, world):
    async with Client(bridge(tmp_path, world, Starter(world[1], register=False))) as c:
        bad = await c.call_tool("start_active_session", {"project": "billing", "name": "ghost"})
    assert bad.is_error and "did not appear" in bad.content[0].text


class Stopper:
    """Stands in for `claude stop`: records the call and removes the session's registry entry."""

    def __init__(self, live):
        self.live = live
        self.calls = []

    async def __call__(self, session_id):
        self.calls.append(session_id)
        for f in self.live.glob("*.json"):
            if json.loads(f.read_text(encoding="utf-8")).get("sessionId") == session_id:
                f.unlink()


def bridge_with_stop(tmp_path, world, starter, stopper, windows=None):
    root, live = world
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    return build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=starter,
        find_program=lambda name: None,  # no terminal here: sessions start in the background
        stop_background=stopper,
        stop_window=windows or Windows(live),  # never the real one: it would end this test's process
        start_seconds=1.0,
    )


async def test_a_session_the_bridge_started_can_be_stopped_and_is_gone_after(tmp_path, world):
    stopper = Stopper(world[1])
    async with Client(bridge_with_stop(tmp_path, world, Starter(world[1]), stopper)) as c:
        await c.call_tool("start_active_session", {"project": "billing", "name": "invoices"})
        out = (await c.call_tool("stop_active_session", {"name": "invoices"})).structured_content
        listed = (await c.call_tool("list_active_sessions", {})).structured_content
        again = (await c.call_tool("stop_active_session", {"name": "invoices"})).structured_content
    assert out == {"name": "invoices", "status": "stopped"}
    assert stopper.calls == ["sid-invoices"]
    assert "invoices" not in {r["name"] for r in listed["sessions"]}
    assert again["status"] == "not_running"


async def test_only_a_session_the_bridge_started_itself_is_ever_stopped(tmp_path, world):
    root, live = world
    record = {"pid": session_pid(live, "my-terminal"), "sessionId": "sid-term", "cwd": str(root / "billing")}
    term = live_session(live, {**record, "name": "my-terminal", "kind": "interactive"})
    stopper, windows = Stopper(live), Windows(live)
    async with Client(bridge_with_stop(tmp_path, world, Starter(live), stopper, windows)) as c:
        out = (await c.call_tool("stop_active_session", {"name": "my-terminal"})).structured_content
    assert out == {"name": "my-terminal", "status": "not_started_here"}
    assert stopper.calls == [] and windows.closed == []
    assert term.exists()


async def test_the_record_of_started_sessions_survives_a_restart_of_the_bridge(tmp_path, world):
    stopper = Stopper(world[1])
    async with Client(bridge_with_stop(tmp_path, world, Starter(world[1]), stopper)) as c:
        await c.call_tool("start_active_session", {"project": "billing", "name": "invoices"})
    async with Client(bridge_with_stop(tmp_path, world, Starter(world[1]), stopper)) as c:  # same database
        out = (await c.call_tool("stop_active_session", {"name": "invoices"})).structured_content
    assert out["status"] == "stopped"


class ModelStarter(Starter):
    async def __call__(self, cwd, name, model=None, effort=None, **how):
        self.models = (model, effort)
        await super().__call__(cwd, name)


async def test_a_session_can_be_started_on_a_chosen_model_and_effort(tmp_path, world):
    starter = ModelStarter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = (
            await c.call_tool("start_active_session", {"project": "billing", "model": "opus", "effort": "high"})
        ).structured_content
        plain = (await c.call_tool("start_active_session", {"project": "billing"})).structured_content
    assert starter.models == (None, None)  # the second start, left to Claude Code's defaults
    assert "first reply" in out["note"] and "first reply" not in plain.get("note", "")


@pytest.mark.parametrize(("field", "value"), [("model", "opus; rm -rf /"), ("model", ""), ("effort", "extreme")])
async def test_only_a_well_formed_model_name_and_a_known_effort_reach_claude_code(tmp_path, world, field, value):
    starter = ModelStarter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        bad = await c.call_tool("start_active_session", {"project": "billing", field: value})
    assert bad.is_error and starter.calls == []


def test_the_background_start_passes_model_and_effort_to_claude_code():
    from claude_voice.transcripts import background_command

    assert background_command("claude", "x") == ["claude", "--bg", "--name", "x"]
    assert background_command("claude", "x", model="opus", effort="max") == [
        "claude",
        "--bg",
        "--name",
        "x",
        "--model",
        "opus",
        "--effort",
        "max",
    ]


def test_a_role_set_to_dont_ask_is_started_with_that_mode():
    from claude_voice.transcripts import background_command

    command = background_command("claude", "x", permission_mode="dontAsk")
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert "--permission-mode" not in background_command("claude", "x")


async def test_starting_the_same_session_twice_gives_back_the_one_already_running(tmp_path, world):
    """A retry after an answer lost on the way must not open a second window."""
    starter = Starter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        first = (
            await c.call_tool("start_active_session", {"project": "billing", "name": "invoices"})
        ).structured_content
        again = (
            await c.call_tool("start_active_session", {"project": "billing", "name": "invoices"})
        ).structured_content
    assert len(starter.calls) == 1
    assert again["claude_session_id"] == first["claude_session_id"] and again["already_running"] is True


class Windows:
    """Stands in for closing a terminal window: records the process and removes its registry entry."""

    def __init__(self, live):
        self.live, self.closed = live, []

    def __call__(self, pid):
        self.closed.append(pid)
        for f in self.live.glob("*.json"):
            if json.loads(f.read_text(encoding="utf-8")).get("pid") == pid:
                f.unlink()


async def test_a_window_the_bridge_opened_can_be_stopped_by_the_bridge(tmp_path, world):
    root, live = world

    async def in_a_window(cwd, name, **how):
        record = {"pid": session_pid(live, name), "sessionId": f"sid-{name}", "cwd": cwd, "name": name}
        live_session(live, {**record, "kind": "interactive"})

    windows, stopper = Windows(live), Stopper(live)
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=in_a_window,
        stop_background=stopper,
        stop_window=windows,
        start_seconds=1.0,
        find_program=lambda n: None,
    )
    async with Client(server) as c:
        await c.call_tool("start_active_session", {"project": "billing", "name": "inv"})
        out = (await c.call_tool("stop_active_session", {"name": "inv"})).structured_content
    assert out["status"] == "stopped" and windows.closed == [session_pid(live, "inv")] and stopper.calls == []


async def test_a_new_project_folder_is_made_only_when_asked(tmp_path, world):
    root, live = world
    starter = Starter(live)
    async with Client(bridge(tmp_path, world, starter)) as c:
        refused = await c.call_tool("start_active_session", {"project": "utgifter", "name": "u"})
        made = (
            await c.call_tool("start_active_session", {"project": "utgifter", "name": "u", "create_folder": True})
        ).structured_content
    assert refused.is_error  # not made by default
    assert (root / "utgifter").is_dir() and made["folder_created"] is True and made["project"] == "utgifter"


@pytest.mark.parametrize("name", ["../escape", "a/b", "/etc", "..", ".hidden", "x" * 80, "with space"])
async def test_a_new_folder_must_be_a_simple_name_under_the_root(tmp_path, world, name):
    root, live = world
    async with Client(bridge(tmp_path, world, Starter(live))) as c:
        out = await c.call_tool("start_active_session", {"project": name, "create_folder": True})
    assert out.is_error and "simple name" in out.content[0].text
    assert sorted(p.name for p in root.iterdir()) == ["billing"]


async def test_an_existing_folder_is_used_as_it_is_and_nothing_is_made(tmp_path, world):
    root, live = world
    (root / "billing" / "keep.txt").write_text("mine", encoding="utf-8", newline="")
    async with Client(bridge(tmp_path, world, Starter(live))) as c:
        out = (
            await c.call_tool("start_active_session", {"project": "billing", "name": "b", "create_folder": True})
        ).structured_content
    assert out["folder_created"] is False and (root / "billing" / "keep.txt").read_text(encoding="utf-8") == "mine"


def test_trusting_a_folder_marks_only_that_folder_and_keeps_every_other_setting(tmp_path):
    from claude_voice import transcripts

    config = tmp_path / ".claude.json"
    config.write_text(
        json.dumps({"theme": "dark", "projects": {"/old": {"hasTrustDialogAccepted": False, "x": 1}}}),
        encoding="utf-8",
        newline="",
    )
    transcripts.trust_folder(tmp_path / "new", config)
    after = json.loads(config.read_text(encoding="utf-8"))
    assert after["theme"] == "dark" and after["projects"]["/old"] == {"hasTrustDialogAccepted": False, "x": 1}
    assert after["projects"][(tmp_path / "new").as_posix()]["hasTrustDialogAccepted"] is True


def test_a_folder_is_trusted_under_the_name_claude_code_looks_it_up_by(tmp_path):
    """Claude Code keys a Windows folder with forward slashes; a backslashed key goes unread."""
    from pathlib import PureWindowsPath

    from claude_voice import transcripts

    config = tmp_path / ".claude.json"
    config.write_text(json.dumps({"projects": {}}), encoding="utf-8", newline="")
    transcripts.trust_folder(PureWindowsPath(r"D:\work\new"), config)  # type: ignore[arg-type]
    assert list(json.loads(config.read_text(encoding="utf-8"))["projects"]) == ["D:/work/new"]


async def test_only_a_folder_the_bridge_just_made_is_trusted_for_claude_code(tmp_path, world):
    root, live = world
    trusted = []
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=Starter(live),
        start_seconds=1.0,
        find_program=lambda n: None,
        trust_folder=trusted.append,
    )
    async with Client(server) as c:
        await c.call_tool("start_active_session", {"project": "utgifter", "name": "u", "create_folder": True})
        await c.call_tool("start_active_session", {"project": "billing", "name": "b", "create_folder": True})
    assert trusted == [root / "utgifter"]  # an existing folder is never trusted on its own


async def test_a_name_already_taken_elsewhere_gets_a_suffix_rather_than_a_clash(tmp_path, world):
    root, live = world
    (root / "other").mkdir()
    record = {"pid": session_pid(live, "busy"), "sessionId": "sid-old", "cwd": str(root / "other")}
    live_session(live, {**record, "name": "invoices", "status": "idle"})
    starter = Starter(live)
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = (await c.call_tool("start_active_session", {"project": "billing", "name": "invoices"})).structured_content
    assert out["name"].startswith("invoices-") and starter.calls == [(str(root / "billing"), out["name"])]


async def test_an_unknown_place_to_start_in_is_refused_before_anything_starts(tmp_path, world):
    starter = Starter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        bad = await c.call_tool("start_active_session", {"project": "billing", "start_in": "moon"})
    assert (
        bad.is_error
        and bad.content[0].text.endswith("start_in is one of: terminal, background")
        and starter.calls == []
    )


async def test_a_start_claude_code_refuses_is_reported_with_its_reason(tmp_path, world):
    async def refuses(cwd, name, **how):
        raise OSError("claude not found")

    async with Client(bridge(tmp_path, world, refuses)) as c:
        bad = await c.call_tool("start_active_session", {"project": "billing", "name": "x"})
    assert bad.is_error and bad.content[0].text.endswith(": Claude Code could not start a session: claude not found")
