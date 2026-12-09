import socket
import subprocess
import sys
import time

import pytest
from langchain_core.tools import tool

from lgagent import catalog
from mcp_helpers import SERVER
from oauth_helpers import run_oauth_server


@pytest.fixture
def builtin_add(monkeypatch):
    @tool
    def add(a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    monkeypatch.setattr(catalog, "TOOLS", [*catalog.TOOLS, add])
    return add


@pytest.fixture(scope="session")
def oauth_url():
    with run_oauth_server() as url:
        yield url


@pytest.fixture(scope="session")
def preset_client_only_url():
    """An OAuth server that does not allow dynamic client registration."""
    with run_oauth_server(dcr=False) as url:
        yield url


@pytest.fixture
def short_lived_oauth_url():
    """An OAuth server whose access tokens expire after 2 seconds."""
    with run_oauth_server(exp=2) as url:
        yield url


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
