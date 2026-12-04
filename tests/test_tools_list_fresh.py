"""#405 R4: the tool list changes when a plugin starts, so a client never keeps an old copy."""

from fakes import FakeClaude
from mcp.client import Client

from claude_voice import config
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


def bridge(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "live").mkdir()
    m = SessionManager(Store(tmp_path / "b.db"), project_root=tmp_path / "src", client_factory=FakeClaude())
    repos = config.Config(config.Repos(), config.Paths(None, None, None, None), None)
    return build_server(
        m,
        conversations=lambda directory=None, limit=None: [],
        live_dir=tmp_path / "live",
        projects_dir=tmp_path / "projects",
        repo_config=repos,
    )


def test_the_tool_list_is_marked_stale_at_once_whatever_the_sdk_default(tmp_path):
    """The SDK fills ttlMs 0 today only by default; the bridge says it itself."""
    hint = bridge(tmp_path)._lowlevel_server.cache_hints["tools/list"]
    assert (hint.ttl_ms, hint.scope) == (0, "private")


async def test_a_client_is_told_the_tool_list_is_stale_at_once(tmp_path):
    async with Client(bridge(tmp_path)) as c:
        listed = await c.list_tools()
    assert (listed.ttl_ms, listed.cache_scope) == (0, "private")
