"""Compatibility entry point: `python mcp_server.py` starts the ForgeAI MCP server."""
from forgeai.mcp_server import server

if __name__ == "__main__":
    server.run(transport="stdio")
