import sys
from pathlib import Path

SERVER = str(Path(__file__).parent / "mcp_server.py")


def stdio_connection(name: str) -> dict:
    """A langchain-mcp-adapters connection to `mcp_server.py`, whose tools are all prefixed with `name` once loaded."""
    return {"transport": "stdio", "command": sys.executable, "args": [SERVER, name, "stdio"]}
