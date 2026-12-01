"""Tool titles come from one shared table, so this repository and its forks extend one file."""

import pytest
from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from claude_voice import titles


def test_the_shared_table_covers_the_tools_of_both_this_bridge_and_the_kelno_fork():
    table = titles.load()
    for name in ("ask_active_session", "side_question", "approve", "peek_session", "guide", "hand_to_desktop"):
        assert table[name].strip(), name
    assert len(set(table.values())) == len(table), "two tools share a title"


async def test_a_tool_takes_its_title_from_the_table_by_its_name():
    mcp = MCPServer("t")
    tool = titles.titled(mcp, {"ping": "Check the bridge answers"})

    @tool()
    def ping() -> str:
        """Answer pong."""
        return "pong"

    listed = {t.name: t for t in await mcp.list_tools()}
    assert listed["ping"].title == "Check the bridge answers"


async def test_an_explicit_title_wins_over_the_table():
    mcp = MCPServer("t")
    tool = titles.titled(mcp, {"ping": "Check the bridge answers"})

    @tool(title="Use this title instead")
    def ping() -> str:
        """Answer pong."""
        return "pong"

    listed = {t.name: t for t in await mcp.list_tools()}
    assert listed["ping"].title == "Use this title instead"


async def test_an_explicit_title_is_allowed_without_a_table_entry():
    mcp = MCPServer("t")
    tool = titles.titled(mcp, {})

    @tool(title="Use this title instead")
    def unnamed() -> str:
        """Answer pong."""
        return "pong"

    listed = {t.name: t for t in await mcp.list_tools()}
    assert listed["unnamed"].title == "Use this title instead"


async def test_the_registered_name_selects_the_title_and_keeps_other_options():
    mcp = MCPServer("t")
    annotations = ToolAnnotations(read_only_hint=True)
    tool = titles.titled(mcp, {"registered": "Check the bridge answers"})

    @tool(name="registered", annotations=annotations)
    def ping() -> str:
        """Answer pong."""
        return "pong"

    listed = {t.name: t for t in await mcp.list_tools()}
    assert set(listed) == {"registered"}
    assert listed["registered"].title == "Check the bridge answers"
    assert listed["registered"].annotations == annotations


def test_a_tool_missing_from_the_table_is_refused_when_it_is_added():
    tool = titles.titled(MCPServer("t"), {})
    with pytest.raises(KeyError, match="no title for tool 'unnamed'"):

        @tool()
        def unnamed() -> str:
            return ""


@pytest.mark.parametrize("title", [None, ""])
async def test_an_empty_title_falls_back_to_the_table_by_the_tool_name(title):
    mcp = MCPServer("t")
    tool = titles.titled(mcp, {"ping": "Check the bridge answers"})

    @tool(title=title)
    def ping() -> str:
        """Answer pong."""
        return "pong"

    listed = {t.name: t for t in await mcp.list_tools()}
    assert listed["ping"].title == "Check the bridge answers"


@pytest.mark.parametrize("title", [None, ""])
def test_a_tool_missing_from_the_table_is_refused_when_its_title_is_empty(title):
    tool = titles.titled(MCPServer("t"), {})
    with pytest.raises(KeyError, match="no title for tool 'unnamed'"):

        @tool(title=title)
        def unnamed() -> str:
            return ""


async def test_a_whitespace_only_title_falls_back_to_the_table_by_the_tool_name():
    mcp = MCPServer("t")
    tool = titles.titled(mcp, {"ping": "Check the bridge answers"})

    @tool(title="   ")
    def ping() -> str:
        """Answer pong."""
        return "pong"

    listed = {t.name: t for t in await mcp.list_tools()}
    assert listed["ping"].title == "Check the bridge answers"


def test_a_tool_missing_from_the_table_is_refused_when_its_title_is_whitespace_only():
    tool = titles.titled(MCPServer("t"), {})
    with pytest.raises(KeyError, match="no title for tool 'unnamed'"):

        @tool(title="   ")
        def unnamed() -> str:
            return ""


@pytest.mark.parametrize("kwargs", [{}, {"title": None}, {"title": ""}, {"title": "   "}])
@pytest.mark.parametrize("table_title", ["", "   "])
def test_a_tool_with_no_usable_title_is_refused(kwargs, table_title):
    tool = titles.titled(MCPServer("t"), {"unnamed": table_title})
    with pytest.raises(KeyError, match="no title for tool 'unnamed'"):

        @tool(**kwargs)
        def unnamed() -> str:
            return ""
