import asyncio
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs, urlsplit

from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata

from .mcp_config import McpServer
from .mcp_credentials import UserTokenStorage

GRANT_TYPES = ["authorization_code", "refresh_token"]


def state_of(url: str) -> str | None:
    return parse_qs(urlsplit(url).query).get("state", [None])[0]


class NeedsAuth(Exception):
    """The server wants an authorization the user has not given (or no longer has)."""


class AuthFailed(Exception):
    """An authorization the user started did not come through. The text is ours, so it is safe to show."""


class Attempt:
    """One interactive authorization: the SDK flow runs in a connection of its own, offers the URL, then waits for the callback."""

    def __init__(self, ttl: float):
        loop = asyncio.get_running_loop()
        self.url: asyncio.Future[str] = loop.create_future()
        self.callback: asyncio.Future[tuple[str, str]] = loop.create_future()
        self.state: str | None = None
        self._ttl = ttl

    async def redirect(self, url: str) -> None:
        if not self.url.done():
            self.state = state_of(url)
            self.url.set_result(url)

    async def wait_callback(self) -> tuple[str, str]:
        return await asyncio.wait_for(self.callback, self._ttl)


async def refuse_redirect(url: str) -> None:
    raise NeedsAuth()


async def refuse_callback() -> tuple[str, str | None]:
    raise NeedsAuth()


class _Provider(OAuthClientProvider):
    async def _initialize(self) -> None:
        await super()._initialize()
        # The SDK forgets when stored tokens expire and would send an expired one, then ask for a new authorization
        # instead of refreshing. Pinned to mcp 1.x; test_expired_tokens_are_refreshed_after_a_restart fails if this stops working.
        self.context.token_expiry_time = self.context.storage.expires_at


def _auth_method(server: McpServer) -> str:
    return "client_secret_post" if server.oauth.get("client_secret") else "none"


def build_auth(
    server: McpServer,
    storage: UserTokenStorage,
    redirect_uri: str,
    redirect_handler: Callable[[str], Awaitable[None]],
    callback_handler: Callable[[], Awaitable[tuple[str, str | None]]],
) -> OAuthClientProvider:
    """The `auth` for a connection to an OAuth server; the two handlers decide whether it may ask the user."""
    metadata = OAuthClientMetadata(
        client_name="lgagent",
        redirect_uris=[redirect_uri],
        grant_types=GRANT_TYPES,
        response_types=["code"],
        scope=server.oauth.get("scope"),
        token_endpoint_auth_method=_auth_method(server),
    )
    return _Provider(server.url, metadata, storage, redirect_handler, callback_handler)


async def seed_client(server: McpServer, storage: UserTokenStorage, redirect_uri: str) -> None:
    """Store the pre-registered client from the config, for servers that do not allow dynamic registration."""
    if "client_id" not in server.oauth:
        return
    await storage.set_client_info(
        OAuthClientInformationFull(
            client_id=server.oauth["client_id"],
            client_secret=server.oauth.get("client_secret"),
            redirect_uris=[redirect_uri],
            token_endpoint_auth_method=_auth_method(server),
            grant_types=GRANT_TYPES,
            response_types=["code"],
            scope=server.oauth.get("scope"),
        )
    )
