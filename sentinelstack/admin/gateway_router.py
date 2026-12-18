"""Secured read-only admin API endpoints for SentinelStack Console."""
from datetime import datetime, timedelta
import math
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Query, Request
from prometheus_client import REGISTRY
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinelstack.auth.dependencies import get_admin_user
from sentinelstack.auth.models import User
from sentinelstack.config import settings
from sentinelstack.database import get_db
from sentinelstack.logging.models import RequestLog
from sentinelstack.proxy.config import RouteRegistry
from sentinelstack.proxy.upstream import CircuitState, UpstreamManager

router = APIRouter(
    prefix="/admin/gateway",
    tags=["Admin Gateway Console"],
    dependencies=[Depends(get_admin_user)],
)

_CURATED_METRIC_PREFIXES = (
    "http_requests_total",
    "http_request_duration_seconds",
    "rate_limit_",
    "redis_circuit_breaker_",
    "log_queue_",
    "log_flush_",
    "aggregation_",
    "worker_running",
    "system_unhandled_errors_total",
    "gateway_",
)


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, math.ceil((pct / 100.0) * len(sorted_vals)) - 1))
    return round(float(sorted_vals[idx]), 2)


def _collect_prometheus_counters() -> Dict[str, Dict[tuple, float]]:
    """Snapshot bounded gateway/proxy Prometheus metrics by metric name and label tuple."""
    snapshot: Dict[str, Dict[tuple, float]] = {}
    for mf in REGISTRY.collect():
        if not mf.name.startswith(_CURATED_METRIC_PREFIXES):
            continue
        series: Dict[tuple, float] = {}
        for sample in mf.samples:
            if sample.name == f"{mf.name}_total" or sample.name == mf.name:
                key = tuple(sorted(sample.labels.items()))
                series[key] = float(sample.value)
        snapshot[mf.name] = series
    return snapshot


@router.get("/routes")
async def get_gateway_routes(request: Request) -> Dict[str, Any]:
    """Return configured reverse-proxy routes (read-only)."""
    registry: Optional[RouteRegistry] = getattr(request.app.state, "route_registry", None)
    if registry is None:
        registry = settings.build_route_registry()

    items = [
        {
            "id": r.id,
            "path_prefix": r.path_prefix,
            "methods": list(r.methods),
            "upstream_id": r.upstream_id,
            "rewrite_prefix": r.rewrite_prefix,
            "timeout_seconds": r.timeout_seconds,
            "enabled": r.enabled,
            "require_auth": r.require_auth,
            "max_retries": r.max_retries,
            "retry_methods": list(r.retry_methods),
            "retry_on_timeout": r.retry_on_timeout,
        }
        for r in registry.routes
    ]
    return {"routes": items, "total": len(items), "mode": "read_only"}


@router.get("/upstreams")
async def get_gateway_upstreams(request: Request) -> Dict[str, Any]:
    """Return multi-instance upstream pools, health states, circuit breakers, and LB stats."""
    manager: Optional[UpstreamManager] = getattr(request.app.state, "upstream_manager", None)
    if manager is None:
        registry = getattr(request.app.state, "route_registry", None) or settings.build_route_registry()
        manager = UpstreamManager(registry.upstreams.values())

    prom = _collect_prometheus_counters()
    lb_selections = prom.get("gateway_load_balancer_selections", {})
    inst_requests = prom.get("gateway_proxy_instance_requests", {})
    hc_checks = prom.get("gateway_upstream_health_checks", {})
    cb_transitions = prom.get("gateway_upstream_circuit_breaker_transitions", {})
    retries_map = prom.get("gateway_proxy_retries", {})
    failovers_map = prom.get("gateway_proxy_failovers", {})
    no_healthy_map = prom.get("gateway_no_healthy_upstream", {})

    total_instances = 0
    healthy_instances = 0
    unhealthy_instances = 0
    open_breakers = 0
    half_open_breakers = 0

    upstreams_out: List[Dict[str, Any]] = []
    for upstream_id, pool in manager.pools.items():
        cfg = pool.config
        instances_out: List[Dict[str, Any]] = []
        for inst in pool.instances:
            total_instances += 1
            if inst.config.enabled and inst.healthy:
                healthy_instances += 1
            else:
                unhealthy_instances += 1

            cb_state = inst.circuit_breaker.state
            if cb_state == CircuitState.OPEN:
                open_breakers += 1
            elif cb_state == CircuitState.HALF_OPEN:
                half_open_breakers += 1

            sel_count = sum(
                v for labels, v in lb_selections.items()
                if dict(labels).get("upstream_id") == upstream_id
                and dict(labels).get("instance_id") == inst.config.id
            )
            req_count = sum(
                v for labels, v in inst_requests.items()
                if dict(labels).get("upstream_id") == upstream_id
                and dict(labels).get("instance_id") == inst.config.id
            )
            hc_healthy = sum(
                v for labels, v in hc_checks.items()
                if dict(labels).get("upstream_id") == upstream_id
                and dict(labels).get("instance_id") == inst.config.id
                and dict(labels).get("outcome") == "healthy"
            )
            hc_unhealthy = sum(
                v for labels, v in hc_checks.items()
                if dict(labels).get("upstream_id") == upstream_id
                and dict(labels).get("instance_id") == inst.config.id
                and dict(labels).get("outcome") == "unhealthy"
            )
            transitions = {
                state: sum(
                    v for labels, v in cb_transitions.items()
                    if dict(labels).get("upstream_id") == upstream_id
                    and dict(labels).get("instance_id") == inst.config.id
                    and dict(labels).get("to_state") == state
                )
                for state in ("open", "half_open", "closed")
            }

            instances_out.append({
                "id": inst.config.id,
                "base_url": inst.config.base_url,
                "weight": inst.config.weight,
                "enabled": inst.config.enabled,
                "healthy": inst.healthy,
                "consecutive_health_failures": inst.consecutive_health_failures,
                "consecutive_health_successes": inst.consecutive_health_successes,
                "last_error": inst.last_error,
                "circuit_breaker": {
                    "state": cb_state.value.upper(),
                    "consecutive_failures": inst.circuit_breaker._consecutive_failures,
                    "transitions": transitions,
                },
                "metrics": {
                    "lb_selections": int(sel_count),
                    "requests_executed": int(req_count),
                    "health_checks_healthy": int(hc_healthy),
                    "health_checks_unhealthy": int(hc_unhealthy),
                },
            })

        upstreams_out.append({
            "id": upstream_id,
            "load_balancing": cfg.load_balancing,
            "timeout_seconds": cfg.timeout_seconds,
            "preserve_host": cfg.preserve_host,
            "forward_auth_headers": cfg.forward_auth_headers,
            "health_check": cfg.health_check.model_dump() if cfg.health_check else None,
            "circuit_breaker_config": cfg.circuit_breaker.model_dump(),
            "metrics": {
                "retries_total": int(sum(v for l, v in retries_map.items() if dict(l).get("upstream_id") == upstream_id)),
                "failovers_total": int(sum(v for l, v in failovers_map.items() if dict(l).get("upstream_id") == upstream_id)),
                "no_healthy_upstream_total": int(sum(v for l, v in no_healthy_map.items() if dict(l).get("upstream_id") == upstream_id)),
            },
            "instances": instances_out,
        })

    return {
        "summary": {
            "total_upstreams": len(upstreams_out),
            "total_instances": total_instances,
            "healthy_instances": healthy_instances,
            "unhealthy_instances": unhealthy_instances,
            "open_circuit_breakers": open_breakers,
            "half_open_circuit_breakers": half_open_breakers,
        },
        "upstreams": upstreams_out,
        "mode": "read_only",
    }


@router.get("/logs")
async def get_request_logs(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    minutes: int = Query(60, ge=1, le=10080),
    method: Optional[str] = Query(None),
    status_class: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Return paginated, filtered request logs without exposing sensitive headers or tokens."""
    cutoff = datetime.utcnow() - timedelta(minutes=minutes)
    filters = [RequestLog.timestamp >= cutoff]

    if method and method.upper() != "ALL":
        filters.append(RequestLog.method == method.upper())
    if status_class in {"2xx", "3xx", "4xx", "5xx"}:
        low = int(status_class[0]) * 100
        filters.append(RequestLog.status_code >= low)
        filters.append(RequestLog.status_code < low + 100)
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        filters.append((RequestLog.path.ilike(pattern)) | (RequestLog.request_id.ilike(pattern)))

    count_stmt = select(func.count(RequestLog.id)).where(*filters)
    total = int((await db.execute(count_stmt)).scalar() or 0)

    items_stmt = (
        select(RequestLog)
        .where(*filters)
        .order_by(desc(RequestLog.timestamp))
        .offset(offset)
        .limit(limit)
    )
    rows = (await db.execute(items_stmt)).scalars().all()

    return {
        "items": [
            {
                "id": row.id,
                "request_id": row.request_id,
                "timestamp": row.timestamp.isoformat() if row.timestamp else None,
                "method": row.method,
                "path": row.path,
                "status_code": row.status_code,
                "latency_ms": round(float(row.latency_ms or 0.0), 2),
                "error_flag": bool(row.error_flag),
                "client_ip": row.client_ip,
                "user_id": row.user_id,
            }
            for row in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/analytics")
async def get_traffic_analytics(
    minutes: int = Query(60, ge=5, le=1440),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Return real traffic analytics, latency percentiles, and status distribution from RequestLog."""
    cutoff = datetime.utcnow() - timedelta(minutes=minutes)
    stmt = (
        select(
            RequestLog.timestamp,
            RequestLog.status_code,
            RequestLog.latency_ms,
            RequestLog.error_flag,
        )
        .where(RequestLog.timestamp >= cutoff)
        .order_by(RequestLog.timestamp)
        .limit(50000)
    )
    rows = (await db.execute(stmt)).all()

    latencies: List[float] = []
    status_dist = {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0}
    buckets: Dict[str, Dict[str, Any]] = {}
    error_count = 0

    for ts, code, lat, err_flag in rows:
        lat_val = float(lat or 0.0)
        latencies.append(lat_val)
        if err_flag or (code is not None and code >= 400):
            error_count += 1
        if code is not None:
            cls = f"{code // 100}xx"
            if cls in status_dist:
                status_dist[cls] += 1
        if ts is not None:
            bkey = ts.replace(second=0, microsecond=0).isoformat()
            if bkey not in buckets:
                buckets[bkey] = {"time": bkey, "requests": 0, "errors": 0, "lat_sum": 0.0}
            buckets[bkey]["requests"] += 1
            if err_flag or (code is not None and code >= 400):
                buckets[bkey]["errors"] += 1
            buckets[bkey]["lat_sum"] += lat_val

    latencies.sort()
    total = len(rows)
    avg_lat = round(sum(latencies) / total, 2) if total else 0.0
    rpm = round(total / minutes, 2) if minutes > 0 else 0.0

    timeseries = [
        {
            "time": b["time"],
            "requests": b["requests"],
            "errors": b["errors"],
            "avg_latency_ms": round(b["lat_sum"] / b["requests"], 2) if b["requests"] else 0.0,
        }
        for b in buckets.values()
    ]

    return {
        "window_minutes": minutes,
        "data_source": "request_logs_sampled_50k" if total == 50000 else "request_logs_exact",
        "summary": {
            "total_requests": total,
            "error_count": error_count,
            "error_rate_percent": round((error_count / total) * 100, 2) if total else 0.0,
            "rpm": rpm,
            "rps": round(total / (minutes * 60), 2) if minutes > 0 else 0.0,
            "avg_latency_ms": avg_lat,
            "p50_latency_ms": _percentile(latencies, 50),
            "p95_latency_ms": _percentile(latencies, 95),
            "p99_latency_ms": _percentile(latencies, 99),
        },
        "status_distribution": status_dist,
        "timeseries": timeseries,
    }


@router.get("/metrics")
async def get_curated_metrics() -> Dict[str, Any]:
    """Return curated, bounded-cardinality Prometheus metrics in operator-friendly JSON."""
    families: List[Dict[str, Any]] = []
    for mf in REGISTRY.collect():
        if not mf.name.startswith(_CURATED_METRIC_PREFIXES):
            continue
        samples_out = []
        for s in mf.samples:
            if s.name.endswith("_created"):
                continue
            samples_out.append({
                "name": s.name,
                "labels": dict(s.labels),
                "value": round(float(s.value), 4),
            })
        families.append({
            "name": mf.name,
            "type": mf.type,
            "documentation": mf.documentation,
            "samples": samples_out[:200],
        })
    return {"metrics": families, "total_families": len(families)}


@router.get("/settings")
async def get_gateway_settings() -> Dict[str, Any]:
    """Return non-secret runtime configuration with explicit editability classification."""
    return {
        "runtime": {
            "app_name": settings.APP_NAME,
            "env": settings.ENV,
            "algorithm": settings.ALGORITHM,
            "access_token_expire_minutes": settings.ACCESS_TOKEN_EXPIRE_MINUTES,
            "rate_limit_failure_mode": settings.RATE_LIMIT_FAILURE_MODE,
            "redis_circuit_breaker_seconds": settings.REDIS_CIRCUIT_BREAKER_SECONDS,
            "trust_fly_client_ip": settings.TRUST_FLY_CLIENT_IP,
            "trusted_proxies_count": len(settings.trusted_proxy_networks),
            "proxy_connect_timeout_seconds": settings.PROXY_CONNECT_TIMEOUT_SECONDS,
            "proxy_read_timeout_seconds": settings.PROXY_READ_TIMEOUT_SECONDS,
            "proxy_write_timeout_seconds": settings.PROXY_WRITE_TIMEOUT_SECONDS,
            "proxy_pool_timeout_seconds": settings.PROXY_POOL_TIMEOUT_SECONDS,
            "proxy_max_connections": settings.PROXY_MAX_CONNECTIONS,
            "proxy_max_keepalive_connections": settings.PROXY_MAX_KEEPALIVE_CONNECTIONS,
            "proxy_keepalive_expiry_seconds": settings.PROXY_KEEPALIVE_EXPIRY_SECONDS,
            "incident_threshold_latency_ms": settings.INCIDENT_THRESHOLD_LATENCY_MS,
            "incident_threshold_error_rate": settings.INCIDENT_THRESHOLD_ERROR_RATE,
            "ai_configured": bool(settings.OPENAI_API_KEY and settings.OPENAI_API_KEY.strip()),
        },
        "capabilities": {
            "routes_editable": False,
            "upstreams_editable": False,
            "circuit_breaker_override": False,
            "runtime_settings_editable": False,
            "reason": "Gateway configuration is immutable and operator-controlled via environment variables.",
        },
    }
