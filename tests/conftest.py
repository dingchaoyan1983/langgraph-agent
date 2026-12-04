import socket
import subprocess
import sys
import time

import pytest

from mcp_helpers import SERVER


@pytest.fixture(scope="session")
def http_server():
    """URL of a streamable-http MCP server named `web`, running in a subprocess."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen([sys.executable, SERVER, "web", "http", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        process.kill()
        raise RuntimeError("test MCP server did not start")
    yield f"http://127.0.0.1:{port}/mcp"
    process.terminate()
    process.wait()
