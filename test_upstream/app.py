"""Minimal, independently deployable FastAPI upstream for live proxy validation."""
import asyncio
import os
from typing import Any, Dict
from fastapi import FastAPI, Path, Query, Request
from fastapi.responses import JSONResponse

_REDACTED_HEADERS = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
})
_SENSITIVE_SUBSTRINGS = ("secret", "token", "password", "api-key", "apikey")


def get_instance_id() -> str:
    return os.getenv("INSTANCE_ID", "upstream-default").strip() or "upstream-default"


def _sanitize_headers(raw_headers: Any) -> Dict[str, str]:
    safe: Dict[str, str] = {}
    for k, v in raw_headers.items():
        lk = k.lower()
        if lk in _REDACTED_HEADERS or any(marker in lk for marker in _SENSITIVE_SUBSTRINGS):
            continue
        safe[k] = v
    return safe


def create_test_upstream_app() -> FastAPI:
    upstream_app = FastAPI(
        title="SentinelStack Test Upstream",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @upstream_app.get("/health")
    async def health() -> Dict[str, str]:
        return {"status": "healthy", "instance_id": get_instance_id()}

    @upstream_app.get("/identity")
    async def identity() -> Dict[str, str]:
        return {
            "service": "sentinelstack-test-upstream",
            "instance_id": get_instance_id(),
        }

    @upstream_app.api_route("/echo", methods=["GET", "POST"])
    async def echo(request: Request) -> Dict[str, Any]:
        payload: Any = None
        if request.method == "POST":
            raw_body = await request.body()
            if raw_body:
                try:
                    payload = await request.json()
                except Exception:
                    payload = raw_body.decode("utf-8", errors="replace")

        return {
            "instance_id": get_instance_id(),
            "method": request.method,
            "path": request.url.path,
            "query_params": dict(request.query_params),
            "headers": _sanitize_headers(request.headers),
            "body": payload,
        }

    @upstream_app.get("/slow")
    async def slow(
        delay_ms: int = Query(1000, ge=0, le=30000),
    ) -> Dict[str, Any]:
        await asyncio.sleep(delay_ms / 1000.0)
        return {
            "status": "ok",
            "instance_id": get_instance_id(),
            "delay_ms": delay_ms,
        }

    @upstream_app.get("/status/{code}")
    async def status_code(
        code: int = Path(..., ge=100, le=599),
    ) -> JSONResponse:
        return JSONResponse(
            status_code=code,
            content={
                "status_code": code,
                "instance_id": get_instance_id(),
            },
        )

    return upstream_app


app = create_test_upstream_app()
