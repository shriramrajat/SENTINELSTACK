"""Unit tests for the controlled test upstream service (test_upstream/app.py)."""
import pytest
from httpx import ASGITransport, AsyncClient

from test_upstream.app import create_test_upstream_app


@pytest.mark.asyncio
class TestControlledUpstreamApp:
    async def test_health_and_identity_expose_configured_instance_id(self, monkeypatch):
        monkeypatch.setenv("INSTANCE_ID", "upstream-alpha")
        app = create_test_upstream_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://up.local") as ac:
            r_h = await ac.get("/health")
            assert r_h.status_code == 200
            assert r_h.json() == {"status": "healthy", "instance_id": "upstream-alpha"}

            r_i = await ac.get("/identity")
            assert r_i.status_code == 200
            assert r_i.json() == {
                "service": "sentinelstack-test-upstream",
                "instance_id": "upstream-alpha",
            }

    async def test_echo_redacts_sensitive_headers_and_preserves_safe_data(self, monkeypatch):
        monkeypatch.setenv("INSTANCE_ID", "upstream-beta")
        app = create_test_upstream_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://up.local") as ac:
            headers = {
                "X-Custom-Trace": "trace-123",
                "Authorization": "Bearer super-secret-jwt",
                "Cookie": "session=secret-cookie",
                "X-Api-Key": "my-api-key",
                "X-Internal-Token": "tok-999",
            }
            r_get = await ac.get("/echo?foo=bar", headers=headers)
            assert r_get.status_code == 200
            data = r_get.json()
            assert data["instance_id"] == "upstream-beta"
            assert data["method"] == "GET"
            assert data["query_params"] == {"foo": "bar"}
            echoed_lower = {k.lower(): v for k, v in data["headers"].items()}
            assert echoed_lower["x-custom-trace"] == "trace-123"
            assert "authorization" not in echoed_lower
            assert "cookie" not in echoed_lower
            assert "x-api-key" not in echoed_lower
            assert "x-internal-token" not in echoed_lower

            r_post = await ac.post("/echo", json={"msg": "hello"}, headers=headers)
            assert r_post.status_code == 200
            assert r_post.json()["body"] == {"msg": "hello"}

    async def test_slow_status_and_no_admin_endpoints(self, monkeypatch):
        monkeypatch.setenv("INSTANCE_ID", "upstream-gamma")
        app = create_test_upstream_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://up.local") as ac:
            r_slow = await ac.get("/slow?delay_ms=10")
            assert r_slow.status_code == 200
            assert r_slow.json()["delay_ms"] == 10

            assert (await ac.get("/slow?delay_ms=50000")).status_code == 422

            r_st = await ac.get("/status/503")
            assert r_st.status_code == 503
            assert r_st.json() == {"status_code": 503, "instance_id": "upstream-gamma"}
            assert (await ac.get("/status/999")).status_code == 422

            # No admin or OpenAPI endpoints exposed
            assert (await ac.get("/admin/gateway/routes")).status_code == 404
            assert (await ac.get("/docs")).status_code == 404
            assert (await ac.get("/openapi.json")).status_code == 404
