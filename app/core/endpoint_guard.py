"""
Guards the addresses users type for their own AI service.

The requests leave from this server, so an address typed by a user could reach
machines only the server can see (a database, a cloud metadata endpoint). In
production those addresses are refused, twice: when the address is typed, and
again on every connection, on the very IP being connected to. The second check
is what stops a public name that later resolves to a private address.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import httpx

from app.core.config import settings
from app.core.exceptions import BadRequestError

Resolver = Callable[[str, int], Awaitable[list[str]]]

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# IPv6 range that carries an IPv4 address (NAT64): judged on what it carries.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class EndpointRefusedError(BadRequestError):
    """The address typed for an AI service may not be used."""

    error_code = "ENDPOINT_REFUSED"


async def resolve(host: str, port: int) -> list[str]:
    """Every IP `host` stands for."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def is_public_ip(value: str) -> bool:
    """False for private, local, reserved or multicast addresses, however they are written."""
    try:
        ip = ipaddress.ip_address(value.split("%")[0])
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _NAT64:
            return is_public_ip(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)))
        embedded = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if embedded is not None:
            return is_public_ip(str(embedded))
    return ip.is_global and not ip.is_multicast


async def public_address(host: str, port: int, resolver: Resolver = resolve) -> str:
    """
    An IP of `host` that is safe to connect to.

    One private address among several is enough to refuse: which one a client
    picks is not ours to bet on.
    """
    try:
        addresses = await resolver(host, port)
    except OSError as exc:
        raise EndpointRefusedError("This address cannot be found") from exc
    if not addresses or not all(is_public_ip(address) for address in addresses):
        raise EndpointRefusedError("Private and local addresses are not allowed")
    return addresses[0]


def normalize_custom_endpoint(raw: str) -> str:
    """
    The address of an OpenAI-compatible API, checked on its form alone.

    https only, except for a server on the developer's own machine.
    """
    url = raw.strip().rstrip("/")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        parsed.port  # noqa: B018 - raises when the port is not a number
    except ValueError as exc:
        raise EndpointRefusedError("The endpoint is not a valid address") from exc

    if not host or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise EndpointRefusedError("The endpoint is not a valid address")

    local = parsed.scheme == "http" and host in _LOCAL_HOSTS and not settings.is_production
    if parsed.scheme != "https" and not local:
        raise EndpointRefusedError("The endpoint must start with https://")
    return url


async def ensure_endpoint_allowed(url: str, resolver: Resolver = resolve) -> None:
    """In production, refuses an address that leads to a private network."""
    if not settings.is_production or not url:
        return
    parsed = urlsplit(url)
    if not parsed.hostname:
        raise EndpointRefusedError("The endpoint is not a valid address")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    await public_address(parsed.hostname, port, resolver)


class PublicOnlyTransport(httpx.AsyncBaseTransport):
    """Connects to the IP it has just checked, never to one looked up again."""

    def __init__(
        self,
        inner: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver = resolve,
    ) -> None:
        # No idle connection is kept: the pool files them by IP, and two names
        # can share one, so a kept connection could serve the wrong name.
        self._inner = inner or httpx.AsyncHTTPTransport(
            limits=httpx.Limits(max_keepalive_connections=0)
        )
        self._resolver = resolver

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        port = request.url.port or (443 if request.url.scheme == "https" else 80)
        address = await public_address(host, port, self._resolver)

        # The Host header and the TLS name stay those of the address typed.
        pinned = httpx.Request(
            method=request.method,
            url=request.url.copy_with(host=address),
            headers=request.headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": host},
        )
        return await self._inner.handle_async_request(pinned)

    async def aclose(self) -> None:
        await self._inner.aclose()


def guarded_transport() -> httpx.AsyncBaseTransport | None:
    """What to send a user's own address through. None = httpx's default."""
    return PublicOnlyTransport() if settings.is_production else None
