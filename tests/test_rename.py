"""rename_session: a running session gets a new name, and its old one still reaches it."""

import json
import logging
import os

import pytest
from mcp.client import Client

from claude_voice import renames, roster
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


class Recorder:
    def __init__(self):
        self.sent = []

    async def __call__(self, name, text):
        self.sent.append((name, text))
        return {"delivered": True}


class FakeTmux:
    """A tmux with one pane per process id given, typing into which renames like Claude Code."""

    def __init__(self, live, panes=None):
        self.live, self.panes, self.typed, self.renamed = live, panes or {}, [], []

        self.sockets = []  # the tmux server each call was aimed at

    def pane(self, pid, socket=None):
        self.sockets.append(("pane", socket))
        return self.panes.get(pid)

    def type(self, pane, text, socket=None):
        self.sockets.append(("type", socket))
        self.typed.append((pane, text))
        for f in self.live.glob("*.json"):
            d = json.loads(f.read_text(encoding="utf-8"))
            if self.panes.get(d["pid"], (None, None))[1] == pane and text.startswith("/rename "):
                f.write_text(json.dumps({**d, "name": text.removeprefix("/rename ")}), encoding="utf-8")

    def rename(self, old, new, socket=None):
        self.sockets.append(("rename", socket))
        self.renamed.append((old, new))


@pytest.fixture
def root(tmp_path):
    (tmp_path / "src" / "word-garden").mkdir(parents=True)
    return tmp_path / "src"


def write(live, pid, sid, name, root, status="idle"):
    record = {"pid": pid, "sessionId": sid, "cwd": str(root / "word-garden"), "name": name, "status": status}
    (live / f"{pid}.json").write_text(json.dumps({**record, "kind": "interactive", "updatedAt": 0}), encoding="utf-8")


@pytest.fixture
def live(tmp_path, root):
    d = tmp_path / "live"
    d.mkdir()
    write(d, os.getpid(), "wg-id", "word-garden", root)
    return d


def server(tmp_path, root, live, tmux=None, deliver=None, sessions_file=None):
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root)
    srv = build_server(
        m,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        deliver=deliver or Recorder(),
        read_transcript=lambda sid, directory: [],
        tmux=tmux or FakeTmux(live),
        sessions_file=sessions_file,
    )
    return srv


async def call(c, name, **args):
    res = await c.call_tool(name, args)
    assert not res.is_error, res.content
    return res.structured_content


async def names(c):
    return [s["name"] for s in (await call(c, "list_active_sessions"))["sessions"]]


async def test_a_renamed_session_is_listed_by_its_new_name(tmp_path, root, live):
    async with Client(server(tmp_path, root, live)) as c:
        out = await call(c, "rename_session", session="word-garden", new_name="word-garden-curriculum")
        assert await names(c) == ["word-garden-curriculum"]
        fleet = await call(c, "fleet_recap")
        tree = await call(c, "session_tree")
    assert out["name"] == "word-garden-curriculum" and out["was"] == "word-garden"
    assert [s["name"] for s in fleet["sessions"]] == ["word-garden-curriculum"]
    assert "word-garden-curriculum" in [n["name"] for n in tree["nodes"]]


async def test_a_message_to_an_old_name_reaches_the_renamed_session(tmp_path, root, live):
    deliver = Recorder()
    async with Client(server(tmp_path, root, live, deliver=deliver)) as c:
        await call(c, "rename_session", session="word-garden", new_name="word-garden-curriculum")
        await call(c, "message_active_session", session="word-garden", message="old")
        await call(c, "message_active_session", session="word-garden-curriculum", message="new")
    # Outside tmux Claude Code still answers to the old name, so that is where it goes.
    assert deliver.sent == [("word-garden", "old"), ("word-garden", "new")]


async def test_a_message_to_an_old_name_arrives_once_claude_code_has_the_new_one(tmp_path, root, live):
    deliver = Recorder()
    tmux = FakeTmux(live, {os.getpid(): ("word-garden", "%1")})
    async with Client(server(tmp_path, root, live, tmux=tmux, deliver=deliver)) as c:
        out = await call(c, "rename_session", session="word-garden", new_name="word-garden-curriculum")
        await call(c, "message_active_session", session="word-garden", message="old")
        assert await names(c) == ["word-garden-curriculum"]
    assert out["claude_code"] == "renamed"
    assert tmux.typed == [("%1", "/rename word-garden-curriculum")]
    assert tmux.renamed == [("word-garden", "word-garden-curriculum")]
    assert deliver.sent == [("word-garden-curriculum", "old")]


async def test_a_rename_types_into_the_pane_on_the_tmux_server_the_sessions_file_recorded(tmp_path, root, live):
    sessions_file = tmp_path / "sessions.toml"
    row = roster.Row("solo", "word-garden", str(root), "wg-id", "", "now", server="/run/user/1000/tmux-1000/voice,9,0")
    roster.write(sessions_file, [row])
    tmux = FakeTmux(live, {os.getpid(): ("word-garden", "%1")})
    async with Client(server(tmp_path, root, live, tmux=tmux, sessions_file=sessions_file)) as c:
        out = await call(c, "rename_session", session="word-garden", new_name="word-garden-curriculum")
    assert out["claude_code"] == "renamed"
    voice = "/run/user/1000/tmux-1000/voice"
    assert tmux.sockets == [("pane", voice), ("type", voice), ("rename", voice)]


def test_the_pane_finder_aims_every_call_at_the_server_it_is_given():
    ran = []

    def run(command):
        ran.append(command)
        return "4242 work %3\n"

    panes = renames.Tmux(run=run)
    voice = "/run/user/1000/tmux-1000/voice"
    assert panes.pane(4242, socket=voice) == ("work", "%3")
    panes.type("%3", "/rename x", socket=voice)
    panes.rename("work", "x", socket=voice)
    assert [command[:3] for command in ran] == [["tmux", "-S", voice]] * 4  # list, two keys, rename


@pytest.mark.parametrize("bad", ["", "word garden", "-flag", "wg/x", "æøå", "a" * 65, "wg;rm"])
async def test_a_session_name_is_letters_digits_dots_underscores_and_dashes(tmp_path, root, live, bad):
    async with Client(server(tmp_path, root, live)) as c:
        res = await c.call_tool("rename_session", {"session": "word-garden", "new_name": bad})
        assert res.is_error and "letters" in res.content[0].text
        assert await names(c) == ["word-garden"]


async def test_a_new_name_already_in_use_is_refused(tmp_path, root, live):
    write(live, os.getppid(), "other-id", "word-garden-manager", root)  # a process that is alive everywhere
    async with Client(server(tmp_path, root, live)) as c:
        res = await c.call_tool("rename_session", {"session": "word-garden", "new_name": "word-garden-manager"})
        assert res.is_error and "in use" in res.content[0].text
        await call(c, "rename_session", session="word-garden-manager", new_name="wg-manager")
        # An old name still answers, so it is taken too.
        res = await c.call_tool("rename_session", {"session": "word-garden", "new_name": "word-garden-manager"})
        assert res.is_error and "in use" in res.content[0].text


async def test_a_busy_session_is_never_typed_into(tmp_path, root, live):
    write(live, os.getpid(), "wg-id", "word-garden", root, status="busy")
    tmux = FakeTmux(live, {os.getpid(): ("word-garden", "%1")})
    async with Client(server(tmp_path, root, live, tmux=tmux)) as c:
        out = await call(c, "rename_session", session="word-garden", new_name="word-garden-curriculum")
        assert await names(c) == ["word-garden-curriculum"]
        assert tmux.typed == []
        assert out["claude_code"] == "busy" and "again" in out["note"]
        # Asked again once it is idle, Claude Code gets the name too.
        write(live, os.getpid(), "wg-id", "word-garden", root, status="idle")
        out = await call(c, "rename_session", session="word-garden-curriculum", new_name="word-garden-curriculum")
    assert out["claude_code"] == "renamed"
    assert tmux.typed == [("%1", "/rename word-garden-curriculum")]


async def test_a_session_outside_tmux_is_renamed_in_the_bridge_only(tmp_path, root, live, caplog):
    caplog.set_level(logging.INFO, logger="claude_voice")
    async with Client(server(tmp_path, root, live)) as c:
        out = await call(c, "rename_session", session="word-garden", new_name="wg")
    assert out["claude_code"] == "not_in_tmux" and "/rename wg" in out["note"]
    assert any("renamed word-garden -> wg" in r.getMessage() for r in caplog.records)


async def test_renaming_an_unknown_session_is_refused(tmp_path, root, live):
    async with Client(server(tmp_path, root, live)) as c:
        res = await c.call_tool("rename_session", {"session": "nope", "new_name": "x"})
    assert res.is_error and "list_active_sessions" in res.content[0].text


async def test_a_name_set_in_claude_code_afterwards_wins(tmp_path, root, live):
    async with Client(server(tmp_path, root, live)) as c:
        await call(c, "rename_session", session="word-garden", new_name="wg")
        write(live, os.getpid(), "wg-id", "typed-by-hand", root)
        assert await names(c) == ["typed-by-hand"]
