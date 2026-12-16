import ipaddress
from typing import Iterable, Optional, Tuple, Union
from starlette.requests import Request

IPNetwork = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]
IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]


def parse_trusted_proxies(raw: str) -> Tuple[IPNetwork, ...]:
    """Parse a comma-separated list of IPv4/IPv6 addresses or CIDRs into network objects."""
    if not raw or not raw.strip():
        return ()

    networks = []
    for item in raw.split(","):
        entry = item.strip()
        if not entry:
            raise ValueError("TRUSTED_PROXIES contains an empty entry.")
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError as exc:
            raise ValueError(f"Invalid TRUSTED_PROXIES entry '{entry}': {exc}") from exc
    return tuple(networks)


def _is_trusted_ip(ip_obj: IPAddress, trusted_networks: Iterable[IPNetwork]) -> bool:
    return any(ip_obj in net for net in trusted_networks)


def _extract_fly_client_ip(request: Request) -> Optional[str]:
    header_values = request.headers.getlist("fly-client-ip")
    if len(header_values) != 1:
        return None

    candidate = header_values[0].strip()
    if not candidate or "," in candidate:
        return None

    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def resolve_client_ip(
    request: Request,
    trusted_networks: Tuple[IPNetwork, ...],
    trust_fly_client_ip: bool = False,
) -> str:
    """
    Resolve the client IP address securely.

    Strategy:
    1. If `trust_fly_client_ip` is enabled, validate `Fly-Client-IP` as a single
       valid IPv4/IPv6 address and return its canonical form if valid.
    2. Otherwise (or if `Fly-Client-IP` is missing/invalid), extract and validate
       the immediate ASGI peer IP (`request.client.host`). If missing or invalid,
       return "unknown" and never trust forwarded headers.
    3. Only inspect `X-Forwarded-For` when `trusted_networks` is non-empty AND
       the immediate peer IP belongs to one of those trusted networks.
    4. Validate every comma-separated hop in `X-Forwarded-For`. If any hop is
       empty or not a valid IPv4/IPv6 address, reject the malformed chain and
       fall back to the immediate peer IP.
    5. Walk the validated chain right-to-left and return the first IP that is
       not in `trusted_networks`. If all hops are trusted proxies, return the
       leftmost IP in the chain.
    """
    if trust_fly_client_ip:
        fly_ip = _extract_fly_client_ip(request)
        if fly_ip is not None:
            return fly_ip
    raw_peer = request.client.host if request.client else None
    if not raw_peer:
        return "unknown"

    try:
        peer_ip = ipaddress.ip_address(raw_peer.strip())
    except ValueError:
        return "unknown"

    peer_str = str(peer_ip)

    if not trusted_networks or not _is_trusted_ip(peer_ip, trusted_networks):
        return peer_str

    header_values = request.headers.getlist("x-forwarded-for")
    if not header_values:
        return peer_str

    combined = ",".join(header_values).strip()
    if not combined:
        return peer_str

    hops: list[IPAddress] = []
    for part in combined.split(","):
        candidate = part.strip()
        if not candidate:
            return peer_str
        try:
            hops.append(ipaddress.ip_address(candidate))
        except ValueError:
            return peer_str

    for hop in reversed(hops):
        if not _is_trusted_ip(hop, trusted_networks):
            return str(hop)

    return str(hops[0])
