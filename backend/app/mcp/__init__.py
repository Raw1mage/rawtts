"""A4.2 FastMCP Streamable-HTTP server package."""

from app.mcp.server import create_mcp_server, mcp_app, register_mcp_tools

__all__ = ["create_mcp_server", "mcp_app", "register_mcp_tools"]
