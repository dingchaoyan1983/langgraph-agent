import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

SERVER = str(Path(__file__).parent / "oauth_server.py")


@contextmanager
def run_oauth_server(exp: int = 3600, dcr: bool = True):
    """URL of the MCP endpoint of a local OAuth-protected server (tool `demo_whoami` once prefixed), running in a subprocess."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {**os.environ, "EXP": str(exp), "DCR": "1" if dcr else "0"}
    process = subprocess.Popen([sys.executable, SERVER, str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        process.kill()
        raise RuntimeError("test OAuth server did not start")
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        process.wait()


async def approve(authorization_url: str) -> str:
    """What the user's browser does: open the authorization URL, get redirected to the callback URL, which nothing listens on."""
    async with httpx.AsyncClient() as http:
        response = await http.get(authorization_url, follow_redirects=False)
    return response.headers["location"]
