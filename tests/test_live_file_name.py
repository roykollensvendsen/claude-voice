"""Every reader of Claude Code's live session files accepts only a file named after its pid (#639).

Claude Code writes each running session's record to `<pid>.json`. A file under any other name
was not written for that process, so no reader may take its row: not the feed, the tree, cv,
or the bridge's own list of running sessions.
"""

import json
import os

from fakes import FakeClaude
from mcp.client import Client

from claude_voice import cv, events, roster, tree
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

NOW = "2026-12-06T10:00+00:00"


def live_folder(tmp_path):
    """A live folder with one honest record and one under a name that is not its pid; both
    name this test's own process, so both would pass a check that only asks whether it runs."""
    live = tmp_path / ".claude" / "sessions"
    live.mkdir(parents=True)
    me = os.getpid()
    for file, sid, name in ((f"{me}.json", "s-own", "own"), ("planted.json", "s-planted", "planted")):
        record = {"pid": me, "sessionId": sid, "name": name, "cwd": str(tmp_path), "status": "idle"}
        (live / file).write_text(json.dumps(record), encoding="utf-8", newline="")
    return live


def test_the_shared_reader_skips_a_live_file_not_named_after_its_pid(tmp_path):
    live = live_folder(tmp_path)
    assert [d["sessionId"] for d in events.read_registry(live)] == ["s-own"]
    assert [d["sessionId"] for d in events.read_live(live)] == ["s-own"]


def test_the_feed_skips_a_live_file_not_named_after_its_pid(tmp_path):
    live = live_folder(tmp_path)
    watcher = events.LiveWatcher(Store(tmp_path / "b.db"), live, tmp_path)
    watcher.check()  # the first look is the baseline
    (live / f"{os.getpid()}.json").unlink()
    assert [(c["session"], c["kind"]) for c in watcher.check()] == [("own", "ended")]


def test_the_tree_skips_a_live_file_not_named_after_its_pid(tmp_path):
    live = live_folder(tmp_path)
    looked = tree.SessionTree(Store(tmp_path / "b.db"), live, tmp_path, projects_dir=tmp_path / "projects")
    assert [d["sessionId"] for d in looked._live()] == ["s-own"]


def test_cv_skips_a_live_file_not_named_after_its_pid(tmp_path, capsys):
    live_folder(tmp_path)
    rows = [
        roster.Row("voice", "own", "/work", "s-own", "", NOW),
        roster.Row("voice", "planted", "/work", "s-planted", "", NOW),
    ]
    roster.write(tmp_path / ".local" / "state" / "claude-voice" / "sessions.toml", rows)
    assert cv.main(["ls"], env={"HOME": str(tmp_path)}, run=lambda command: "") == 0
    assert capsys.readouterr().out.splitlines() == ["voice own     idle", "voice planted gone"]


async def test_the_bridge_skips_a_live_file_not_named_after_its_pid(tmp_path):
    live = live_folder(tmp_path)
    m = SessionManager(Store(tmp_path / "b.db"), project_root=tmp_path, client_factory=FakeClaude())
    bridge = build_server(m, conversations=lambda **k: [], live_dir=live, projects_dir=tmp_path / "projects")
    async with Client(bridge) as c:
        listed = (await c.call_tool("list_active_sessions", {})).structured_content
    assert "s-planted" not in json.dumps(listed)
    assert "s-own" in json.dumps(listed)
