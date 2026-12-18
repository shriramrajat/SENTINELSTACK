from functools import lru_cache
from typing import Iterable, List, Optional, Tuple
from urllib.parse import urlsplit
from starlette.datastructures import Headers

# RFC 9110 / RFC 7230 hop-by-hop headers (must never be forwarded).
HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
})

# Client-supplied forwarding headers that must be stripped to prevent spoofing.
FORWARDING_HEADERS_TO_STRIP = frozenset({
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-forwarded-port",
    "x-real-ip",
    "fly-client-ip",
})

AUTH_HEADERS = frozenset({"authorization", "cookie", "set-cookie"})
_BASE_BLOCKED_REQUEST_HEADERS = HOP_BY_HOP_HEADERS | FORWARDING_HEADERS_TO_STRIP | {"host"}


@lru_cache(maxsize=256)
def _upstream_netloc(upstream_base_url: str) -> str:
    return urlsplit(upstream_base_url).netloc


def build_upstream_headers(
    incoming_headers: Headers,
    *,
    upstream_base_url: str,
    client_ip: str,
    request_id: str,
    request_scheme: str,
    preserve_host: bool = False,
    forward_auth_headers: bool = True,
) -> List[Tuple[str, str]]:
    """
    Build sanitized request headers to forward to an upstream service.
    - Strips hop-by-hop headers (including those named in `Connection`).
    - Strips client-supplied forwarding headers (`X-Forwarded-*`, `Forwarded`, `Fly-Client-IP`).
    - Strips `Content-Length` when `Transfer-Encoding` is present.
    - Sets `Host` to upstream netloc unless `preserve_host=True`.
    - Sets `X-Forwarded-For`, `X-Forwarded-Proto`, `X-Forwarded-Host`, and `X-Request-ID`.
    """
    dynamic_hop_by_hop: Optional[set[str]] = None
    has_transfer_encoding = False
    original_host: Optional[str] = None
    candidates: List[Tuple[str, str, str]] = []

    for name, value in incoming_headers.items():
        lower = name.lower()
        if lower == "host":
            if original_host is None:
                original_host = value
            continue
        if lower == "connection":
            if dynamic_hop_by_hop is None:
                dynamic_hop_by_hop = set()
            for part in value.split(","):
                token = part.strip().lower()
                if token:
                    dynamic_hop_by_hop.add(token)
            continue
        if lower == "transfer-encoding":
            has_transfer_encoding = True
            continue
        if lower in _BASE_BLOCKED_REQUEST_HEADERS:
            continue
        if not forward_auth_headers and lower in AUTH_HEADERS:
            continue
        candidates.append((lower, name, value))

    if dynamic_hop_by_hop or has_transfer_encoding:
        extra_blocked = dynamic_hop_by_hop or set()
        if has_transfer_encoding:
            extra_blocked.add("content-length")
        out = [(name, value) for lower, name, value in candidates if lower not in extra_blocked]
    else:
        out = [(name, value) for _, name, value in candidates]

    target_host = original_host if (preserve_host and original_host) else _upstream_netloc(upstream_base_url)
    out.append(("Host", target_host))

    if client_ip and client_ip != "unknown":
        out.append(("X-Forwarded-For", client_ip))
    out.append(("X-Forwarded-Proto", request_scheme or "http"))
    if original_host:
        out.append(("X-Forwarded-Host", original_host))
    out.append(("X-Request-ID", request_id))

    return out


def filter_upstream_response_headers(
    upstream_headers: Iterable[Tuple[str, str]],
) -> List[Tuple[str, str]]:
    """
    Filter upstream response headers before returning to the downstream client.
    Removes hop-by-hop headers and `Content-Length` when `Transfer-Encoding` was
    chunked so Starlette/Uvicorn frames the streamed response cleanly.
    """
    dynamic_hop_by_hop: Optional[set[str]] = None
    has_transfer_encoding = False
    candidates: List[Tuple[str, str, str]] = []

    for name, value in upstream_headers:
        lower = name.lower()
        if lower == "connection":
            if dynamic_hop_by_hop is None:
                dynamic_hop_by_hop = set()
            for part in value.split(","):
                token = part.strip().lower()
                if token:
                    dynamic_hop_by_hop.add(token)
            continue
        if lower == "transfer-encoding":
            has_transfer_encoding = True
            continue
        if lower in HOP_BY_HOP_HEADERS:
            continue
        candidates.append((lower, name, value))

    if dynamic_hop_by_hop or has_transfer_encoding:
        extra_blocked = dynamic_hop_by_hop or set()
        if has_transfer_encoding:
            extra_blocked.add("content-length")
        return [(name, value) for lower, name, value in candidates if lower not in extra_blocked]

    return [(name, value) for _, name, value in candidates]
