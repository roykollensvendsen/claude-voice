"""'Has anything happened since I last asked?' — a cheap delta for polling voice clients."""

from pathlib import Path

import pytest
from fakes import Call, FakeClaude, init, result, say
from live_files import live_session, session_file, session_pid
from mcp.client import Client

from claude_voice.approvals import ApprovalBroker
from claude_voice.events import LiveWatcher
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


@pytest.fixture
def root(tmp_path):
    (tmp_path / "src" / "app").mkdir(parents=True)
    (tmp_path / "src" / "lib").mkdir()
    return tmp_path / "src"


@pytest.fixture
def live(tmp_path):
    d = tmp_path / "live"
    d.mkdir()
    return d


def put(live, name, status, cwd, sid=None):
    """A running session's record, in the file Claude Code names after the session's process."""
    record = {"pid": session_pid(live, name), "sessionId": sid or f"id-{name}", "cwd": cwd, "name": name}
    live_session(live, {**record, "status": status})


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "b.db")


def kinds(items):
    return [(i["session"], i["kind"]) for i in items]


def test_first_look_records_nothing_but_sets_the_baseline(store, live, root):
    put(live, "app-1", "busy", str(root / "app"))
    w = LiveWatcher(store, live, root)
    assert w.check() == []


def test_status_changes_become_events(store, live, root):
    put(live, "app-1", "busy", str(root / "app"))
    put(live, "lib-1", "idle", str(root / "lib"))
    w = LiveWatcher(store, live, root)
    w.check()

    put(live, "app-1", "idle", str(root / "app"))  # busy -> idle: finished
    put(live, "lib-1", "waiting", str(root / "lib"))  # needs the user
    put(live, "new-1", "busy", str(root / "app"))  # appeared
    events = w.check()

    assert sorted(kinds(events)) == [
        ("app-1", "finished"),
        ("lib-1", "needs_input"),
        ("new-1", "started"),
    ]


def test_a_session_that_goes_away_is_reported_as_ended(store, live, root):
    put(live, "app-1", "idle", str(root / "app"))
    w = LiveWatcher(store, live, root)
    w.check()
    session_file(live, "app-1").unlink()
    assert kinds(w.check()) == [("app-1", "ended")]


def test_sessions_outside_the_root_are_ignored(store, live, root):
    w = LiveWatcher(store, live, root)
    w.check()
    put(live, "secret", "busy", "/elsewhere")
    assert w.check() == []


def test_baseline_survives_a_restart(store, live, root, tmp_path):
    put(live, "app-1", "busy", str(root / "app"))
    LiveWatcher(store, live, root).check()
    put(live, "app-1", "idle", str(root / "app"))
    again = LiveWatcher(Store(tmp_path / "b.db"), live, root)
    assert kinds(again.check()) == [("app-1", "finished")]


# -- which project a session's folder is in, read the same way by the watcher and the tree --


def _project_readers(store, live, root):
    from claude_voice.tree import SessionTree

    return [LiveWatcher(store, live, root)._project, SessionTree(store, live, root)._project]


def test_a_folder_under_the_root_is_named_by_its_path_from_the_root(store, live, root):
    (root / "app" / "deep").mkdir()
    for project in _project_readers(store, live, root):
        assert project(str(root)) == "."
        assert project(str(root / "app")) == "app"
        assert project(str(root / "app" / "deep")) == str(Path("app") / "deep")
        assert project(str(root / "app" / ".." / "lib")) == "lib"


def test_no_folder_or_one_outside_the_root_is_in_no_project(store, live, root, tmp_path):
    (tmp_path / "srcfoo").mkdir()
    for project in _project_readers(store, live, root):
        assert project(None) is None
        assert project("") is None
        assert project(str(tmp_path)) is None
        assert project(str(tmp_path / "srcfoo")) is None  # shares the root's name as a prefix only
        assert project(str(root / ".." / "srcfoo")) is None


def test_a_link_into_the_root_is_read_where_it_leads(store, live, root, tmp_path):
    link = tmp_path / "link"
    try:
        link.symlink_to(root / "lib", target_is_directory=True)
    except OSError:
        pytest.skip("this system cannot make a link")
    for project in _project_readers(store, live, root):
        assert project(str(link)) == "lib"


# -- the MCP tool ------------------------------------------------------------------


def server(store, live, root, *scripts, approvals=True):
    broker = ApprovalBroker(store) if approvals else None
    m = SessionManager(store, project_root=root, client_factory=FakeClaude(*scripts), approvals=broker)
    return m, broker, build_server(m, conversations=lambda **k: [], live_dir=live)


async def call(client, name, **args):
    res = await client.call_tool(name, args)
    assert not res.is_error, res.content
    return res.structured_content


async def test_whats_new_returns_only_the_delta_since_the_cursor(store, live, root):
    put(live, "term-1", "busy", str(root / "lib"))
    m, _, srv = server(store, live, root, [init("c"), say("Working."), result("Done: fixed.", "c")])
    async with Client(srv) as c:
        first = await call(c, "whats_new")
        assert first["events"] == []

        s = await call(c, "create_session", project="app", label="bugfix")
        await call(c, "send_task", session_id=s["id"], prompt="fix it")
        await m.wait(s["id"])
        put(live, "term-1", "idle", str(root / "lib"))

        second = await call(c, "whats_new", cursor=first["cursor"])
        got = kinds(second["events"])
        assert ("bugfix", "finished") in got
        assert ("term-1", "finished") in got
        finished = next(e for e in second["events"] if e["session"] == "bugfix")
        assert finished["text"] == "bugfix finished. Done: fixed."
        term = next(e for e in second["events"] if e["session"] == "term-1")
        assert term["text"] == "term-1 has finished and is waiting."

        third = await call(c, "whats_new", cursor=second["cursor"])
        assert third["events"] == []


async def test_whats_new_flags_approvals_and_errors(store, live, root):
    from claude_agent_sdk import ToolPermissionContext

    async def ask(options):
        await options.can_use_tool("Bash", {"command": "make"}, ToolPermissionContext())

    m, broker, srv = server(store, live, root, [Call(ask)])
    async with Client(srv) as c:
        start = await call(c, "whats_new")
        s = await call(c, "create_session", project="app", label="build")
        await call(c, "send_task", session_id=s["id"], prompt="build")
        for _ in range(200):
            if broker.pending():
                break
            import asyncio

            await asyncio.sleep(0.01)
        out = await call(c, "whats_new", cursor=start["cursor"])
        needs = next(e for e in out["events"] if e["kind"] == "needs_approval")
        assert needs["session"] == "build"
        assert needs["text"] == "build wants to run Bash: make. Yes or no?"
        assert needs["approval_id"]
        assert needs["tool"] == "Bash"
        assert needs["input"] == {"command": "make"}
        await call(c, "cancel", session_id=s["id"])


async def test_a_bad_cursor_starts_over(store, live, root):
    _, _, srv = server(store, live, root)
    async with Client(srv) as c:
        out = await call(c, "whats_new", cursor="garbage")
    assert "cursor" in out


def test_spoken_texts_never_carry_an_approval_number(store, live, root):
    from claude_voice.events import bridge_events

    s = store.create_session(str(root / "app"), label="build")
    store.add_event(s["id"], "approval_requested", {"id": "7", "tool": "Bash", "input": {"command": "ls"}})
    store.add_event(s["id"], "approval_expired", {"id": "7"})
    texts = [e["text"] for e in bridge_events(store, 0)]
    assert texts == ["build wants to run Bash: ls. Yes or no?", "An approval for build expired and was refused."]
    assert not any("7" in text for text in texts)


async def test_a_reply_to_the_courier_is_news_the_voice_reads(store, live, root, monkeypatch):
    from claude_voice import transcripts

    monkeypatch.setattr(transcripts._courier, "on_reply", None)
    _, _, srv = server(store, live, root)
    async with Client(srv) as c:
        first = await call(c, "whats_new")
        transcripts._courier.on_reply("billing", "Pong. The build is green.")
        out = await call(c, "whats_new", cursor=first["cursor"])
    assert kinds(out["events"]) == [("billing", "reply")]
    assert out["events"][0]["text"] == "Reply from billing: Pong. The build is green."
