"""A small MCP server for the end-to-end test (MCP Python SDK 2.x): refund raises, so its result has
isError; lookup returns an empty list."""
from mcp.server.mcpserver import MCPServer

server = MCPServer("billing")


@server.tool()
def refund(q: str) -> str:
    """Refund an order."""
    raise ValueError("refund rejected: order already settled")


@server.tool()
def lookup(q: str) -> str:
    """Look up orders."""
    return '{"results": [], "total": 0}'


server.run()
