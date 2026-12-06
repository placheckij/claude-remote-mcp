"""Which addresses count as the LAN, and the URLs on it the gateway may be made to call."""

import ipaddress

import httpx

PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


class BadUrl(ValueError):
    """A URL not of the form asked for; the message says which form."""


class NotOnLan(ValueError):
    """A URL whose host isn't on the LAN; the message says so."""


def is_lan(address: str) -> bool:
    """A private, loopback or link-local address."""
    ip = _ip(address)
    return ip is not None and (
        ip.is_loopback or ip.is_link_local or _in_private_network(ip)
    )


def is_loopback(address: str) -> bool:
    ip = _ip(address)
    return ip is not None and ip.is_loopback


def address(value: str) -> str | None:
    """`value` as an IP address, an IPv4-mapped IPv6 one as IPv4; None if it isn't one."""
    ip = _ip(value)
    return None if ip is None else str(ip)


EXAMPLE_BRIDGE_URL = "http://192.168.1.20:8765"


def bridge_url(value: str) -> str:
    """An agent-bridge's address, without a trailing "/": http or https, a host and maybe a
    port, nothing after them."""
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        url = None
    if (
        url is None
        or url.scheme not in ("http", "https")
        or not url.host
        or url.path not in ("", "/")
        or url.query
    ):
        raise BadUrl(f"The address must be like {EXAMPLE_BRIDGE_URL}.")
    return value.rstrip("/")


def lan_url(value: str) -> str:
    """A bridge's address (bridge_url), refused unless it is http to an IP address on the
    LAN: the gateway calls it, and mustn't be made to call anything else."""
    value = bridge_url(value)
    url = httpx.URL(value)
    if url.scheme != "http":
        raise BadUrl(f"The address must be like {EXAMPLE_BRIDGE_URL}.")
    if not is_lan(url.host):
        raise NotOnLan(
            f"{url.host} isn't a private, loopback or link-local IP address; the gateway calls only those."
        )
    return value


def check_private_url(value: str) -> None:
    """Refused unless an http:// URL with a private IP address as host (not loopback or
    link-local: the gateway posts to it, and mustn't be made to post to itself or to a
    metadata service), no credentials, query or fragment."""
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        url = None
    if (
        url is None
        or url.scheme != "http"
        or url.userinfo
        or url.query
        or url.fragment
        or not _private(url.host)
    ):
        raise BadUrl(
            "The url must be like http://192.168.1.20:9000/events: http, an IP address in a private range "
            "(10/8, 172.16/12, 192.168/16, fc00::/7), no credentials, no query or fragment."
        )


def _private(host: str) -> bool:
    ip = _ip(host)
    return ip is not None and _in_private_network(ip)


def _in_private_network(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(ip in network for network in PRIVATE_NETWORKS)


def _ip(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The IP address, an IPv4-mapped IPv6 one as IPv4; None if `address` isn't one."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped:
        return ip.ipv4_mapped
    return ip
