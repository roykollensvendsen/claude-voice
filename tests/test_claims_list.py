"""The manager reads which role holds which issue, and which claims meet on a file (issue claims v1, #614)."""

from __future__ import annotations

from mcp.client import Client

from claude_voice import claims
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


def held(store: Store) -> claims.Claims:
    ticks = iter(range(1000, 2000))
    c = claims.Claims(store, lambda _role: None, clock=lambda: float(next(ticks)))
    c.take("owner/repo", 7, "b5", ["src/a.py", "tests/test_a.py"])
    c.take("owner/repo", 8, "b6", ["src/*.py"])
    c.take("owner/other", 9, "b6", ["src/a.py"])
    return c


def test_the_claims_list_shows_every_overlap_between_expected_files(tmp_path):
    board = held(Store(tmp_path / "b.db")).board()
    assert [(c["repo"], c["issue"], c["holder"]) for c in board["claims"]] == [
        ("owner/repo", 7, "b5"),
        ("owner/repo", 8, "b6"),
        ("owner/other", 9, "b6"),
    ]
    assert board["claims"][0]["files"] == ["src/a.py", "tests/test_a.py"]
    assert board["overlaps"] == [{"claims": ["owner/repo#7", "owner/repo#8"], "file": "src/a.py"}]


async def test_the_claims_list_tool_shows_the_claims_the_bridge_holds(tmp_path):
    store = Store(tmp_path / "b.db")
    held(store)
    m = SessionManager(store, project_root=tmp_path)
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=tmp_path / "live",
        org_folders=[],
        projects_dir=tmp_path / "p",
        proof=True,
    )
    async with Client(server) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        res = await client.call_tool("claims_list", {})
    assert tools["claims_list"].annotations is not None and tools["claims_list"].annotations.read_only_hint
    assert not res.is_error, res.content
    said = res.structured_content
    assert [c["issue"] for c in said["claims"]] == [7, 8, 9]
    assert said["overlaps"] == [{"claims": ["owner/repo#7", "owner/repo#8"], "file": "src/a.py"}]
