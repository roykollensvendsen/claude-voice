"""The made-up plugin and machine of the bridge whose tools scripts/tool_surface.py lists.

The plugin is an MCP server answered in memory, so no plugin process starts. The machine is
only its approved listing: the bridge asks nothing of a machine until a tool is called.
"""

from typing import Any

from mcp.client import Client
from mcp.server import MCPServer

MACHINE_LISTING: dict[str, dict[str, Any]] = {
    "agent_info": {
        "description": "Which machine this is and what its agent offers.",
        "schema": {"type": "object", "properties": {}},
        "read_only": True,
    },
}


def porch_light() -> MCPServer:
    """A stand-in for a porch light's plugin: one read and one request."""
    server = MCPServer("porch", instructions="Call porch_request only after the owner's own yes.")

    @server.tool(description="Whether the porch light is on.")
    async def porch_status() -> dict:
        return {"light": "off"}

    @server.tool()
    async def porch_request(action: str) -> dict:
        """Ask to switch the porch light on or off."""
        return {"token": "t1", "action": action}

    return server


def plugin_client(params: Any) -> Client:
    """The bridge's way to reach a plugin, answered by the stand-in in memory."""
    return Client(porch_light())
