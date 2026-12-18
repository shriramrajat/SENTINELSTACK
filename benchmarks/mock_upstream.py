"""Deterministic lightweight ASGI upstream server for SentinelStack benchmarks."""
import argparse
import asyncio
import json
import os
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

_MEDIUM_PAYLOAD = json.dumps({"items": [{"id": i, "name": f"item-{i}", "active": True} for i in range(250)]}).encode()
_LARGE_CHUNK = b"X" * 16384  # 16 KiB * 16 = 256 KiB


def create_upstream_app(instance_name: str) -> Starlette:
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "instance": instance_name})

    async def fast(request: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "instance": instance_name, "path": request.url.path})

    async def create_item(request: Request) -> Response:
        try:
            body = await request.body()
        except ClientDisconnect:
            return Response(status_code=499)
        return JSONResponse(
            {"created": True, "instance": instance_name, "bytes": len(body)},
            status_code=201,
        )

    async def user_profile(request: Request) -> JSONResponse:
        user_id = request.path_params["user_id"]
        if user_id == "missing":
            return JSONResponse({"detail": "not found", "instance": instance_name}, status_code=404)
        return JSONResponse(
            {
                "user_id": user_id,
                "instance": instance_name,
                "payload_size": len(_MEDIUM_PAYLOAD),
                "data": [{"idx": i, "tag": "alpha"} for i in range(120)],
            }
        )

    async def large_stream(request: Request) -> StreamingResponse:
        async def _gen():
            for _ in range(16):
                yield _LARGE_CHUNK

        return StreamingResponse(
            _gen(),
            media_type="application/octet-stream",
            headers={"X-Upstream-Instance": instance_name},
        )

    async def error_endpoint(request: Request) -> JSONResponse:
        return JSONResponse({"error": "upstream_error", "instance": instance_name}, status_code=500)

    async def slow_endpoint(request: Request) -> JSONResponse:
        delay = float(request.query_params.get("delay", "0.05"))
        await asyncio.sleep(delay)
        return JSONResponse({"ok": True, "delay": delay, "instance": instance_name})

    return Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/fast", fast, methods=["GET"]),
            Route("/items", create_item, methods=["POST"]),
            Route("/users/{user_id}/profile", user_profile, methods=["GET"]),
            Route("/large", large_stream, methods=["GET"]),
            Route("/error", error_endpoint, methods=["GET"]),
            Route("/slow", slow_endpoint, methods=["GET"]),
        ]
    )


if __name__ == "__main__":
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--instance", type=str, default=os.getenv("UPSTREAM_INSTANCE", "up-1"))
    args = parser.parse_args()

    uvicorn.run(
        create_upstream_app(args.instance),
        host="127.0.0.1",
        port=args.port,
        log_level="warning",
        access_log=False,
    )
