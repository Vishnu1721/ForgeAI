"""Compatibility entry point: `python mcp_server.py` starts the ForgeAI MCP server on stdio.

Configure the tenant and role with FORGE_MCP_TENANT (default demo) and FORGE_MCP_ROLE (default sales).
"""
from forgeai.mcp_server import main

if __name__ == "__main__":
    main()
