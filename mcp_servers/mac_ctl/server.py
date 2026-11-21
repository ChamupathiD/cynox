"""FastMCP server exposing the mac_ctl tools. Run: uv run python -m mcp_servers.mac_ctl.server"""
from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from mcp_servers.mac_ctl import tools

mcp = MCPServer("friday-mac-ctl")

for _fn in (
    tools.open_app,
    tools.quit_app,
    tools.set_volume,
    tools.get_volume,
    tools.get_datetime,
    tools.create_note,
):
    mcp.tool()(_fn)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
