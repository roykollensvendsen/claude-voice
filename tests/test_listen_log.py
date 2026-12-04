"""#405 step 1, the cheapest proof: each listen stream a client opens leaves one line naming what
it asks to hear about, and one when it closes with the tool list changes published meanwhile."""

import logging

from mcp.types import SubscriptionsListenRequestParams

from claude_voice import config, listen_log
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


def params(**notifications):
    return SubscriptionsListenRequestParams(notifications=notifications)


async def test_each_listen_stream_is_logged_with_what_it_asks_for(caplog):
    changes = listen_log.ToolChanges()

    async def handler(ctx, p):
        return "done"

    listen = listen_log.logged(handler, changes)
    with caplog.at_level(logging.INFO, logger="claude_voice.listen"):
        assert await listen(None, params(toolsListChanged=True, promptsListChanged=True)) == "done"
    assert "listen opened, asks for: toolsListChanged, promptsListChanged" in caplog.text


async def test_a_listen_stream_that_asks_for_nothing_says_so(caplog):
    async def handler(ctx, p):
        return None

    with caplog.at_level(logging.INFO, logger="claude_voice.listen"):
        await listen_log.logged(handler, listen_log.ToolChanges())(None, params())
    assert "listen opened, asks for: nothing" in caplog.text


async def test_a_closed_listen_stream_logs_the_tool_list_changes_published_while_open(caplog):
    changes = listen_log.ToolChanges()
    changes.count = 5  # changes before the stream opened are not its own

    async def handler(ctx, p):
        changes.count += 2
        raise RuntimeError("the client went away")

    with caplog.at_level(logging.INFO, logger="claude_voice.listen"):
        try:
            await listen_log.logged(handler, changes)(None, params(toolsListChanged=True))
        except RuntimeError:
            pass
    assert "listen closed; 2 tool list changes published while it was open" in caplog.text


async def test_a_listen_stream_names_how_many_resources_it_follows_never_which(caplog):
    async def handler(ctx, p):
        return None

    with caplog.at_level(logging.INFO, logger="claude_voice.listen"):
        await listen_log.logged(handler, listen_log.ToolChanges())(None, params(resourceSubscriptions=["file:///a/b"]))
    assert "asks for: 1 resources" in caplog.text
    assert "file:///a/b" not in caplog.text


def test_the_bridge_logs_each_listen_stream_a_client_opens(tmp_path):
    manager = SessionManager(Store(tmp_path / "bridge.db"), project_root=tmp_path)
    empty = config.Config(config.Repos(), config.Paths(None, None, None, None), None)
    server = build_server(manager, conversations=lambda **k: [], live_dir=tmp_path / "live", repo_config=empty)
    entry = server._lowlevel_server._request_handlers["subscriptions/listen"]
    assert getattr(entry.handler, "logs_listen", False)
