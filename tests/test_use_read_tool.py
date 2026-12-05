"""#405: use_read_tool reaches, in a call already running, a plugin's approved read-only tool,
and nothing else: no tool that presses, no unapproved tool, no bridge core tool."""

import json

import pytest
from fakes import FakeClaude
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from test_plugins import bridge

from claude_voice import config, plugins
from claude_voice import server as server_module
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

GARAGE = config.PluginSpec(
    name="garage",
    command="garage-door-mcp",
    args=["--simulated"],
    cwd="/home/x/garage-door",
    tools=["garage_status", "garage_confirm"],
    timeout=2.0,
)
LOOKS = ToolAnnotations(read_only_hint=True)


def garage(status_looks=True, description="Where the door is."):
    """A garage whose status only reads (unless told otherwise) and whose confirm presses."""
    server = MCPServer("garage")
    pressed = []

    @server.tool(annotations=LOOKS if status_looks else None, description=description)
    async def garage_status() -> dict:
        return {"door": "closed"}

    @server.tool()
    async def garage_confirm(token: str = "") -> dict:
        """Press the button."""
        pressed.append(token)
        return {"say": "Pressed."}

    return server, pressed


async def use(server, name, arguments=None):
    async with Client(server) as c:
        given = {"name": name} if arguments is None else {"name": name, "arguments": arguments}
        return await c.call_tool("use_read_tool", given)


def refused(out):
    """The call was refused by use_read_tool itself, not because the tool is missing."""
    text = " ".join(getattr(c, "text", "") for c in out.content)
    return out.is_error and "not a read-only plugin tool" in text


async def test_use_read_tool_reaches_a_plugins_approved_read_only_tool(tmp_path):
    fake, _ = garage()
    out = await use(bridge(tmp_path, [GARAGE], factory=lambda p: Client(fake)), "garage_status", {})
    assert not out.is_error and out.structured_content == {"door": "closed"}


async def test_use_read_tool_reaches_only_a_plugin_tool_approved_and_listed_as_read_only(tmp_path):
    fake, pressed = garage()
    out = await use(bridge(tmp_path, [GARAGE], factory=lambda p: Client(fake)), "garage_confirm", {"token": "t"})
    assert refused(out) and pressed == []


async def test_a_tool_live_marked_read_only_but_not_so_approved_is_refused(tmp_path):
    """b2: the mark that counts is the approved one; a listing that turns read-only waits."""
    approvals = tmp_path / "approved.json"
    was, _ = garage(status_looks=False)
    plugins.approve(GARAGE, plugins.Plugin(GARAGE, lambda p: Client(was)).listing(), approvals)
    now, _ = garage(status_looks=True)
    store = Store(tmp_path / "b.db")
    (tmp_path / "home").mkdir()
    m = SessionManager(store, project_root=tmp_path / "home", client_factory=FakeClaude())
    repos = config.Config(config.Repos(), config.Paths(None, None, None, None), None, plugins=[GARAGE])
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=tmp_path / "live",
        repo_config=repos,
        plugin_approvals=approvals,
        plugin_client=lambda p: Client(now),
    )
    out = await use(server, "garage_status", {})
    assert refused(out)


async def test_use_read_tool_refuses_every_core_tool(tmp_path):
    fake, _ = garage()
    server = bridge(tmp_path, [GARAGE], factory=lambda p: Client(fake))
    async with Client(server) as c:
        core = {t.name for t in (await c.list_tools()).tools} - {"garage_status", "garage_confirm"}
    assert {"start_role", "update_bridge", "health", "use_read_tool"} <= core
    for name in sorted(core):
        assert refused(await use(server, name, {})), name


async def test_use_read_tool_refuses_a_name_that_is_no_tool(tmp_path):
    fake, _ = garage()
    assert refused(await use(bridge(tmp_path, [GARAGE], factory=lambda p: Client(fake)), "garage_arm", {}))


async def test_without_arguments_the_tool_is_described_from_the_approved_listing(tmp_path):
    fake, _ = garage()
    out = await use(bridge(tmp_path, [GARAGE], factory=lambda p: Client(fake)), "garage_status")
    said = out.structured_content
    assert said["tool"] == "garage_status" and said["description"].startswith("Where the door is.")
    assert said["input_schema"]["type"] == "object"


async def test_what_use_read_tool_describes_is_capped(tmp_path):
    fake, _ = garage(description="x" * 3000)
    said = (await use(bridge(tmp_path, [GARAGE], factory=lambda p: Client(fake)), "garage_status")).structured_content
    assert len(said["description"]) == plugins.DESCRIBE_CHARS
    assert len(json.dumps(said["input_schema"])) <= plugins.SCHEMA_CHARS

    class Wide:
        """A tool whose schema is longer than the cap: it is left out, with a note."""

        name, description = "garage_status", "Where the door is."
        parameters = {"type": "object", "properties": {f"p{i}": {"type": "string"} for i in range(400)}}

    wide = plugins.described(Wide())
    assert wide["input_schema"] is None and "too long" in wide["schema_note"]


@pytest.mark.parametrize("on", [True, False])
async def test_the_owner_can_turn_use_read_tool_off(tmp_path, on):
    store = Store(tmp_path / "b.db")
    (tmp_path / "home").mkdir()
    m = SessionManager(store, project_root=tmp_path / "home", client_factory=FakeClaude())
    repos = config.Config(config.Repos(), config.Paths(None, None, None, None), None, voice=config.Voice(on))
    server = build_server(m, conversations=lambda **k: [], live_dir=tmp_path / "live", repo_config=repos)
    async with Client(server) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert ("use_read_tool" in names) is on


async def test_use_read_tool_only_reads(tmp_path):
    fake, _ = garage()
    async with Client(bridge(tmp_path, [GARAGE], factory=lambda p: Client(fake))) as c:
        listed = {t.name: t for t in (await c.list_tools()).tools}
    assert listed["use_read_tool"].annotations.read_only_hint is True


async def test_a_call_through_use_read_tool_is_timed_under_the_tool_it_reaches(tmp_path, caplog):
    """Timings under the outer name alone would hide which plugin tool is slow."""
    fake, _ = garage()
    caplog.set_level("INFO", logger="claude_voice")
    await use(bridge(tmp_path, [GARAGE], factory=lambda p: Client(fake)), "garage_status", {})
    timed = {t["name"] for t in server_module.METRICS.snapshot()["tools"]}
    assert "use_read_tool:garage_status" in timed
    assert "mcp tools/call use_read_tool:garage_status -> ok" in caplog.text


@pytest.mark.parametrize(
    ("params", "named"),
    [
        ({"name": "use_read_tool", "arguments": {"name": "weather_now"}}, "use_read_tool:weather_now"),
        ({"name": "use_read_tool", "arguments": {"name": "x" * 65}}, "use_read_tool"),
        ({"name": "use_read_tool", "arguments": {"name": "a b"}}, "use_read_tool"),
        ({"name": "use_read_tool", "arguments": {"name": 3}}, "use_read_tool"),
        ({"name": "use_read_tool", "arguments": "weather_now"}, "use_read_tool"),
        ({"name": "health", "arguments": {"name": "weather_now"}}, "health"),
    ],
)
def test_only_a_plain_tool_name_is_added_to_the_timing_key(params, named):
    """The voice chooses the inner name, so only a short plain name may become a key."""
    assert server_module.tool_named(params) == named


async def test_the_log_names_the_tool_use_read_tool_reached(tmp_path, caplog):
    fake, _ = garage()
    caplog.set_level("INFO", logger="claude_voice")
    await use(bridge(tmp_path, [GARAGE], factory=lambda p: Client(fake)), "garage_status", {})
    assert "use_read_tool -> garage_status" in caplog.text
