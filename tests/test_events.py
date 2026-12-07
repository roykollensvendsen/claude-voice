"""'Has anything happened since I last asked?' — a cheap delta for polling voice clients."""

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


# -- the watcher's look, pinned before it is split ---------------------------------


def test_a_session_without_a_name_is_not_watched(store, live, root):
    w = LiveWatcher(store, live, root)
    w.check()
    put(live, "", "busy", str(root / "app"))
    assert w.check() == []


def test_a_change_of_status_with_no_spoken_kind_records_nothing(store, live, root):
    put(live, "app-1", "idle", str(root / "app"))
    w = LiveWatcher(store, live, root)
    w.check()
    put(live, "app-1", "shell", str(root / "app"))
    assert w.check() == []
    put(live, "app-1", "busy", str(root / "app"))
    assert kinds(w.check()) == []  # shell -> busy has no kind either
    put(live, "app-1", "idle", str(root / "app"))
    put(live, "app-1", "busy", str(root / "app"), sid="id-new")
    assert w.check() == []  # a new session id under the same status says nothing


def test_an_idle_session_that_starts_again_is_working(store, live, root):
    put(live, "app-1", "idle", str(root / "app"))
    w = LiveWatcher(store, live, root)
    w.check()
    put(live, "app-1", "busy", str(root / "app"))
    [item] = w.check()
    assert (item["kind"], item["text"], item["project"]) == ("working", "app-1 is working.", "app")


def test_the_watcher_returns_only_the_changes_of_this_look_with_their_sentences(store, live, root):
    put(live, "app-1", "busy", str(root / "app"))
    w = LiveWatcher(store, live, root)
    w.check()
    w.record("tree", "reshaped", "the tree changed")
    put(live, "new-1", "busy", str(root / "lib"))
    session_file(live, "app-1").unlink()
    got = {i["session"]: (i["kind"], i["text"], i["project"]) for i in w.check()}
    assert got == {
        "new-1": ("started", "new-1 started in lib.", "lib"),
        "app-1": ("ended", "app-1 has ended.", None),
    }
    assert w.check() == []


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
