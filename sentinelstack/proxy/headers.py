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


def _parse_connection_tokens(headers: Iterable[Tuple[str, str]]) -> set[str]:
    tokens: set[str] = set()
    for name, value in headers:
        if name.lower() == "connection":
            for part in value.split(","):
                token = part.strip().lower()
                if token:
                    tokens.add(token)
    return tokens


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
    - Strips `Content-Length` (recomputed/streamed by httpx).
    - Sets `Host` to upstream netloc unless `preserve_host=True`.
    - Sets `X-Forwarded-For`, `X-Forwarded-Proto`, `X-Forwarded-Host`, and `X-Request-ID`.
    """
    raw_items = list(incoming_headers.items())
    dynamic_hop_by_hop = _parse_connection_tokens(raw_items)
    blocked = HOP_BY_HOP_HEADERS | dynamic_hop_by_hop | FORWARDING_HEADERS_TO_STRIP | {"host"}
    if any(k.lower() == "transfer-encoding" for k, _ in raw_items):
        blocked = blocked | {"content-length"}
    if not forward_auth_headers:
        blocked = blocked | AUTH_HEADERS

    out: List[Tuple[str, str]] = []
    original_host: Optional[str] = None

    for name, value in raw_items:
        lower = name.lower()
        if lower == "host" and original_host is None:
            original_host = value
        if lower in blocked:
            continue
        out.append((name, value))

    upstream_host = urlsplit(upstream_base_url).netloc
    target_host = original_host if (preserve_host and original_host) else upstream_host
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
    raw_items = list(upstream_headers)
    dynamic_hop_by_hop = _parse_connection_tokens(raw_items)
    blocked = HOP_BY_HOP_HEADERS | dynamic_hop_by_hop

    has_transfer_encoding = any(k.lower() == "transfer-encoding" for k, _ in raw_items)
    if has_transfer_encoding:
        blocked = blocked | {"content-length"}

    return [(k, v) for k, v in raw_items if k.lower() not in blocked]
