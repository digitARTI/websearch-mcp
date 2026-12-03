import asyncio
import ipaddress
from collections.abc import Awaitable, Callable

Resolver = Callable[[str], Awaitable[set[str]]]


class BlockedAddress(Exception):
    """The host is, or resolves to, a non-public address."""


async def default_resolver(host: str) -> set[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    return {info[4][0] for info in infos}


_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_6TO4 = ipaddress.ip_network("2002::/16")
_REJECT_V6 = [
    ipaddress.ip_network("::/96"),  # deprecated IPv4-compatible
    ipaddress.ip_network("::ffff:0:0:0/96"),  # IPv4-translated (SIIT)
    ipaddress.ip_network("fec0::/10"),  # deprecated site-local
    ipaddress.ip_network("64:ff9b:1::/48"),  # local-use NAT64
]


def _is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.IPv4Address(ip.packed[12:])
        elif ip in _6TO4:
            ip = ipaddress.IPv4Address(ip.packed[2:6])
        elif any(ip in n for n in _REJECT_V6):
            return False
    # is_global covers private, loopback, link-local, CGNAT, reserved, unspecified;
    # multicast is rejected explicitly because some ranges report is_global.
    return ip.is_global and not ip.is_multicast


async def check_public(host: str, resolver: Resolver | None = None) -> None:
    """Raise BlockedAddress unless every address `host` maps to is globally routable.

    Known accepted limit (DNS rebinding): the name is resolved here and then
    resolved again by the HTTP client when it connects, so a hostile DNS server
    could answer differently between the two lookups. The window is tiny and the
    risk is accepted; it is listed under Known limits in the README.
    """
    name = host.strip()
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    try:
        ips = {ipaddress.ip_address(name)}  # literal IP: no DNS
    except ValueError:
        resolved = await (resolver or default_resolver)(name)
        try:
            ips = {ipaddress.ip_address(r) for r in resolved}
        except ValueError as e:
            raise BlockedAddress(host) from e
    if not ips or not all(_is_public(ip) for ip in ips):
        raise BlockedAddress(host)
