"""A tiny MCP server for tests: `python mcp_server.py <name> stdio` or `python mcp_server.py <name> http <port>`."""

import sys

from mcp.server.fastmcp import FastMCP, Image

name, transport = sys.argv[1], sys.argv[2]
mcp = FastMCP(name, port=int(sys.argv[3]) if transport == "http" else 8000)


@mcp.tool()
def echo(text: str) -> str:
    """Echo the text back, tagged with the server name."""
    return f"{name}:{text}"


@mcp.tool()
def whoami() -> str:
    """Name of this server."""
    return name


@mcp.tool()
def picture() -> Image:
    """An image, which the engine cannot show to the model."""
    return Image(data=b"\x89PNG", format="png")


@mcp.tool(name="bad.name")
def dotted() -> str:
    """A tool whose name the model API would refuse."""
    return "x"


@mcp.tool(name="b_c")
def b_c() -> str:
    """Together with a server called `a`, this collides with tool `c` of a server called `a_b`."""
    return "b_c"


@mcp.tool(name="c")
def c() -> str:
    """See b_c."""
    return "c"


@mcp.tool(name="long_" + "x" * 60)
def long_name() -> str:
    """A tool whose prefixed name is over 64 characters."""
    return "long"


mcp.run(transport="stdio" if transport == "stdio" else "streamable-http")
