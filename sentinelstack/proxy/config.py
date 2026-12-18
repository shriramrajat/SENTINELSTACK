from dataclasses import dataclass
import json
import re
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

ALLOWED_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
DEFAULT_RETRY_METHODS = ("GET", "HEAD", "PUT", "DELETE", "OPTIONS")
ALLOWED_LB_STRATEGIES = frozenset({"round_robin", "weighted_round_robin"})
_ALLOWED_SCHEMES = frozenset({"http", "https"})
_PARAM_SEGMENT_RE = re.compile(r"^\{[a-zA-Z_][a-zA-Z0-9_]*\}$")


def _validate_upstream_base_url(v: str) -> str:
    if not isinstance(v, str) or not v.strip():
        raise ValueError("Upstream base_url must be non-empty.")
    raw = v.strip()
    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise ValueError(
            f"Unsupported upstream URL scheme '{parsed.scheme}'. Only http and https are allowed."
        )
    if not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Upstream base_url '{raw}' must include a valid host.")
    if parsed.username or parsed.password:
        raise ValueError("Upstream base_url must not embed credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError("Upstream base_url must not include query parameters or fragments.")
    normalized_path = parsed.path.rstrip("/")
    return f"{parsed.scheme.lower()}://{parsed.netloc}{normalized_path}"


def _normalize_path_prefix(path: str) -> str:
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Path must be a non-empty string.")
    cleaned = path.strip()
    if "?" in cleaned or "#" in cleaned:
        raise ValueError(f"Path '{path}' must not contain query strings or fragments.")
    if not cleaned.startswith("/"):
        raise ValueError(f"Path '{path}' must start with '/'.")
    segments = [seg for seg in cleaned.split("/") if seg]
    if any(seg in {".", ".."} for seg in segments):
        raise ValueError(f"Path '{path}' must not contain '.' or '..' segments.")
    if not segments:
        return "/"
    return "/" + "/".join(segments)


class UpstreamInstanceConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    base_url: str
    weight: int = 1
    enabled: bool = True

    @field_validator("id")
    @classmethod
    def validate_id(cls, v: str) -> str:
        cleaned = v.strip() if isinstance(v, str) else ""
        if not cleaned:
            raise ValueError("Upstream instance id must be non-empty.")
        return cleaned

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, v: str) -> str:
        return _validate_upstream_base_url(v)

    @field_validator("weight")
    @classmethod
    def validate_weight(cls, v: int) -> int:
        if v < 1 or v > 1000:
            raise ValueError("Upstream instance weight must be between 1 and 1000.")
        return int(v)


class HealthCheckConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    enabled: bool = True
    path: str = "/health"
    interval_seconds: float = 10.0
    timeout_seconds: float = 2.0
    unhealthy_threshold: int = 3
    healthy_threshold: int = 2

    @field_validator("path")
    @classmethod
    def validate_path(cls, v: str) -> str:
        return _normalize_path_prefix(v)

    @field_validator("interval_seconds", "timeout_seconds")
    @classmethod
    def validate_positive_floats(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("Health-check interval_seconds and timeout_seconds must be > 0.")
        return float(v)

    @field_validator("unhealthy_threshold", "healthy_threshold")
    @classmethod
    def validate_thresholds(cls, v: int) -> int:
        if v < 1:
            raise ValueError("Health-check thresholds must be >= 1.")
        return int(v)


class CircuitBreakerConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    failure_threshold: int = 5
    recovery_timeout_seconds: float = 30.0
    half_open_max_probes: int = 1

    @field_validator("failure_threshold", "half_open_max_probes")
    @classmethod
    def validate_positive_ints(cls, v: int) -> int:
        if v < 1:
            raise ValueError("Circuit-breaker failure_threshold and half_open_max_probes must be >= 1.")
        return int(v)

    @field_validator("recovery_timeout_seconds")
    @classmethod
    def validate_recovery_timeout(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("Circuit-breaker recovery_timeout_seconds must be > 0.")
        return float(v)


class UpstreamConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    base_url: Optional[str] = None
    instances: Tuple[UpstreamInstanceConfig, ...] = ()
    load_balancing: str = "round_robin"
    health_check: Optional[HealthCheckConfig] = None
    circuit_breaker: CircuitBreakerConfig = CircuitBreakerConfig()
    timeout_seconds: Optional[float] = None
    preserve_host: bool = False
    forward_auth_headers: bool = True

    @field_validator("id")
    @classmethod
    def validate_id(cls, v: str) -> str:
        cleaned = v.strip() if isinstance(v, str) else ""
        if not cleaned:
            raise ValueError("Upstream id must be non-empty.")
        return cleaned

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return _validate_upstream_base_url(v)

    @field_validator("load_balancing")
    @classmethod
    def validate_load_balancing(cls, v: str) -> str:
        cleaned = v.strip().lower() if isinstance(v, str) else ""
        if cleaned not in ALLOWED_LB_STRATEGIES:
            raise ValueError(
                f"Invalid load_balancing '{v}'. Must be one of: {', '.join(sorted(ALLOWED_LB_STRATEGIES))}."
            )
        return cleaned

    @field_validator("timeout_seconds")
    @classmethod
    def validate_timeout(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and v <= 0:
            raise ValueError("Upstream timeout_seconds must be > 0.")
        return v

    @model_validator(mode="after")
    def validate_instances_or_base_url(self) -> "UpstreamConfig":
        if self.base_url is not None and self.instances:
            raise ValueError(
                f"Upstream '{self.id}' cannot specify both 'base_url' and 'instances'."
            )
        if self.base_url is None and not self.instances:
            raise ValueError(
                f"Upstream '{self.id}' must specify either 'base_url' or at least one instance."
            )
        if self.base_url is not None:
            default_inst = UpstreamInstanceConfig(id=f"{self.id}-default", base_url=self.base_url)
            object.__setattr__(self, "instances", (default_inst,))
            return self

        seen_ids: set[str] = set()
        for inst in self.instances:
            if inst.id in seen_ids:
                raise ValueError(
                    f"Duplicate instance id '{inst.id}' in upstream '{self.id}'."
                )
            seen_ids.add(inst.id)
        return self


class RouteConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    path_prefix: str
    upstream_id: str
    methods: Tuple[str, ...] = tuple(sorted(ALLOWED_HTTP_METHODS))
    rewrite_prefix: Optional[str] = None
    timeout_seconds: Optional[float] = None
    enabled: bool = True
    require_auth: bool = False
    max_retries: int = 0
    retry_methods: Tuple[str, ...] = DEFAULT_RETRY_METHODS
    retry_on_timeout: bool = False

    @field_validator("id", "upstream_id")
    @classmethod
    def validate_non_empty_ids(cls, v: str) -> str:
        cleaned = v.strip() if isinstance(v, str) else ""
        if not cleaned:
            raise ValueError("Route id and upstream_id must be non-empty.")
        return cleaned

    @field_validator("path_prefix")
    @classmethod
    def validate_path_prefix(cls, v: str) -> str:
        return _normalize_path_prefix(v)

    @field_validator("rewrite_prefix")
    @classmethod
    def validate_rewrite_prefix(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if not isinstance(v, str) or not v.strip():
            return None
        return _normalize_path_prefix(v)

    @field_validator("methods", "retry_methods", mode="before")
    @classmethod
    def validate_methods(cls, v: Iterable[str]) -> Tuple[str, ...]:
        if isinstance(v, str):
            items = [m.strip().upper() for m in v.split(",") if m.strip()]
        else:
            items = [str(m).strip().upper() for m in v if str(m).strip()]
        if not items:
            raise ValueError("Route methods must contain at least one HTTP method.")
        invalid = [m for m in items if m not in ALLOWED_HTTP_METHODS]
        if invalid:
            raise ValueError(f"Unsupported HTTP methods: {', '.join(invalid)}")
        # Deduplicate while preserving deterministic order
        return tuple(dict.fromkeys(items))

    @field_validator("max_retries")
    @classmethod
    def validate_max_retries(cls, v: int) -> int:
        if v < 0 or v > 10:
            raise ValueError("Route max_retries must be between 0 and 10.")
        return int(v)

    @field_validator("timeout_seconds")
    @classmethod
    def validate_timeout(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and v <= 0:
            raise ValueError("Route timeout_seconds must be > 0.")
        return v


@dataclass(frozen=True)
class MatchedRoute:
    route: RouteConfig
    upstream: UpstreamConfig
    matched_prefix: str
    params: Dict[str, str]


def _pattern_segments(path_pattern: str) -> List[str]:
    if path_pattern == "/":
        return []
    return [seg for seg in path_pattern.split("/") if seg]


def _normalize_pattern_key(path_pattern: str) -> str:
    """Normalize parameter names so '/api/users/{id}' and '/api/users/{user_id}' share a structural key."""
    segs = _pattern_segments(path_pattern)
    if not segs:
        return "/"
    return "/" + "/".join("{}" if _PARAM_SEGMENT_RE.match(s) else s for s in segs)


def _route_sort_key(route: RouteConfig) -> Tuple[int, int, str]:
    segs = _pattern_segments(route.path_prefix)
    static_count = sum(1 for s in segs if not _PARAM_SEGMENT_RE.match(s))
    # More segments first, more static segments first, lexicographical tie-breaker
    return (-len(segs), -static_count, route.id)


def _match_prefix(pattern: str, incoming_path: str) -> Optional[Tuple[str, Dict[str, str]]]:
    """
    Match `pattern` against `incoming_path` on segment boundaries.
    Returns (matched_raw_prefix, extracted_params) or None.
    """
    if pattern == "/":
        return "/", {}

    pat_segs = _pattern_segments(pattern)
    raw_trimmed = incoming_path.lstrip("/")
    raw_segs = [s for s in raw_trimmed.split("/") if s] if raw_trimmed else []

    if len(raw_segs) < len(pat_segs):
        return None

    params: Dict[str, str] = {}
    matched_raw_segs: List[str] = []
    for pat_seg, req_seg in zip(pat_segs, raw_segs):
        if _PARAM_SEGMENT_RE.match(pat_seg):
            param_name = pat_seg[1:-1]
            params[param_name] = req_seg
            matched_raw_segs.append(req_seg)
        elif pat_seg == req_seg:
            matched_raw_segs.append(req_seg)
        else:
            return None

    return "/" + "/".join(matched_raw_segs), params


def rewrite_request_path(
    incoming_path: str,
    matched_prefix: str,
    rewrite_prefix: Optional[str],
) -> str:
    """
    Deterministically rewrite `incoming_path` by replacing `matched_prefix`
    with `rewrite_prefix`, preserving trailing slashes and encoded segments.
    """
    if not incoming_path.startswith("/"):
        incoming_path = "/" + incoming_path

    if rewrite_prefix is None:
        return incoming_path

    if matched_prefix == "/":
        remainder = incoming_path
    else:
        remainder = incoming_path[len(matched_prefix):]

    if rewrite_prefix == "/":
        if not remainder:
            return "/"
        return remainder if remainder.startswith("/") else "/" + remainder

    if not remainder:
        return rewrite_prefix
    if remainder == "/":
        return rewrite_prefix + "/"
    if remainder.startswith("/"):
        return rewrite_prefix + remainder
    return f"{rewrite_prefix}/{remainder}"


class RouteRegistry:
    """Immutable, deterministic registry of configured upstreams and routes."""

    def __init__(
        self,
        upstreams: Iterable[UpstreamConfig],
        routes: Iterable[RouteConfig],
    ):
        upstream_map: Dict[str, UpstreamConfig] = {}
        for upstream in upstreams:
            if upstream.id in upstream_map:
                raise ValueError(f"Duplicate upstream id '{upstream.id}'.")
            upstream_map[upstream.id] = upstream

        route_map: Dict[str, RouteConfig] = {}
        seen_path_methods: set[Tuple[str, str]] = set()
        validated_routes: List[RouteConfig] = []

        for route in routes:
            if route.id in route_map:
                raise ValueError(f"Duplicate route id '{route.id}'.")
            if route.upstream_id not in upstream_map:
                raise ValueError(
                    f"Route '{route.id}' references unknown upstream '{route.upstream_id}'."
                )
            norm_pattern = _normalize_pattern_key(route.path_prefix)
            for method in route.methods:
                key = (norm_pattern, method)
                if key in seen_path_methods:
                    raise ValueError(
                        f"Ambiguous route configuration for path '{route.path_prefix}' and method '{method}'."
                    )
                seen_path_methods.add(key)
            route_map[route.id] = route
            validated_routes.append(route)

        self.upstreams: Dict[str, UpstreamConfig] = upstream_map
        self.routes: Tuple[RouteConfig, ...] = tuple(
            sorted(validated_routes, key=_route_sort_key)
        )
        self._route_entries: Tuple[Tuple[RouteConfig, str], ...] = tuple(
            (r, _normalize_pattern_key(r.path_prefix)) for r in self.routes
        )

    @classmethod
    def from_json_strings(cls, upstreams_json: str, routes_json: str) -> "RouteRegistry":
        upstreams_raw = json.loads(upstreams_json) if upstreams_json.strip() else []
        routes_raw = json.loads(routes_json) if routes_json.strip() else []
        if not isinstance(upstreams_raw, list):
            raise ValueError("PROXY_UPSTREAMS must be a JSON array.")
        if not isinstance(routes_raw, list):
            raise ValueError("PROXY_ROUTES must be a JSON array.")
        upstreams = [UpstreamConfig(**item) for item in upstreams_raw]
        routes = [RouteConfig(**item) for item in routes_raw]
        return cls(upstreams=upstreams, routes=routes)

    def resolve(
        self, path: str, method: str
    ) -> Tuple[Optional[MatchedRoute], Tuple[str, ...]]:
        """
        Resolve `(path, method)` against configured routes.

        Returns:
            (MatchedRoute, ()) if a route matches path and method (note: caller
            must check `matched.route.enabled`).
            (None, allowed_methods) if path matches one or more routes but not
            `method` (405).
            (None, ()) if no route matches `path` (404).
        """
        norm_method = method.strip().upper()
        path_matched_routes: List[Tuple[RouteConfig, str, str, Dict[str, str]]] = []

        for route, norm_pattern in self._route_entries:
            match = _match_prefix(route.path_prefix, path)
            if match is not None:
                matched_prefix, params = match
                path_matched_routes.append((route, norm_pattern, matched_prefix, params))

        if not path_matched_routes:
            return None, ()

        # Pick the highest-precedence structural path match; if method matches, return it.
        # Multiple routes with the same structural pattern (e.g. '/users/{id}' and
        # '/users/{user_id}') and disjoint methods are all checked before returning 405.
        top_norm_pattern = path_matched_routes[0][1]
        allowed_methods: List[str] = []

        for route, norm_pattern, matched_prefix, params in path_matched_routes:
            if norm_pattern != top_norm_pattern:
                break
            if norm_method in route.methods:
                return (
                    MatchedRoute(
                        route=route,
                        upstream=self.upstreams[route.upstream_id],
                        matched_prefix=matched_prefix,
                        params=params,
                    ),
                    (),
                )
            allowed_methods.extend(route.methods)

        return None, tuple(dict.fromkeys(allowed_methods))
