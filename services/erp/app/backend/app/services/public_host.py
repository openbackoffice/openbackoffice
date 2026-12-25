"""Where the server may go when somebody ELSE chose the address.

A Bolt Card names its issuer, a user pastes a calendar address: in both cases
the server fetches it, from inside the LAN. Without this check that is a way to
make it read the router's page or a neighbour container (SSRF).

The caller connects to the address returned here, not to the name again: a
second lookup could answer differently.
"""
import asyncio
import ipaddress
import logging
import socket
from typing import Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

Resolver = Callable[[str, int], Awaitable[list[str]]]


class HostNotFound(Exception):
    pass


class HostNotPublic(Exception):
    pass


async def _resolve(host: str, port: int) -> list[str]:
    """Test seam: the suite replaces this with a fixed answer."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


async def public_address(host: str, port: int, resolve: Optional[Resolver] = None) -> str:
    """One address for `host`, after proving EVERY address it has is public.

    All of them, not the first: a name that resolves to one public and one
    private address would otherwise be a coin toss away from the LAN. IPv4
    first, because the containers have no IPv6 route.
    """
    try:
        candidates = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            candidates = await (resolve or _resolve)(host, port)
        except (OSError, UnicodeError) as exc:
            raise HostNotFound(host) from exc
    if not candidates:
        raise HostNotFound(host)
    ips = [ipaddress.ip_address(addr.split("%", 1)[0]) for addr in candidates]
    for ip in ips:
        if not ip.is_global:
            logger.warning("Refused: %s resolves to non-public %s", host, ip)
            raise HostNotPublic(host)
    return str(min(ips, key=lambda ip: ip.version))
