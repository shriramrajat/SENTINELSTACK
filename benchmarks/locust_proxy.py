"""Locust workload for benchmarking SentinelStack reverse proxy & resilience."""
import json
from locust import HttpUser, task, between

_POST_BODY = json.dumps({"name": "bench-item", "tags": ["a", "b", "c"], "blob": "y" * 900})
_JSON_HEADERS = {"Content-Type": "application/json"}


class ProxyGatewayUser(HttpUser):
    wait_time = between(0.0, 0.01)

    @task(5)
    def get_fast(self):
        with self.client.get("/api/v1/fast", name="GET /api/v1/fast", catch_response=True) as resp:
            if resp.status_code != 200:
                resp.failure(f"unexpected status {resp.status_code}")

    @task(2)
    def post_item(self):
        with self.client.post(
            "/api/v1/items",
            data=_POST_BODY,
            headers=_JSON_HEADERS,
            name="POST /api/v1/items",
            catch_response=True,
        ) as resp:
            if resp.status_code != 201:
                resp.failure(f"unexpected status {resp.status_code}")

    @task(2)
    def get_user_profile(self):
        uid = "missing" if (id(self) % 5 == 0) else "user-42"
        expected = 404 if uid == "missing" else 200
        with self.client.get(
            f"/api/v1/users/{uid}/profile",
            name="GET /api/v1/users/{id}/profile",
            catch_response=True,
        ) as resp:
            if resp.status_code != expected:
                resp.failure(f"expected {expected}, got {resp.status_code}")
            else:
                resp.success()

    @task(1)
    def get_large_stream(self):
        with self.client.get("/api/v2/large", name="GET /api/v2/large", catch_response=True) as resp:
            if resp.status_code != 200 or len(resp.content) != 262144:
                resp.failure(f"status={resp.status_code} bytes={len(resp.content)}")

    @task(1)
    def get_upstream_error(self):
        with self.client.get("/api/v1/error", name="GET /api/v1/error", catch_response=True) as resp:
            if resp.status_code != 500:
                resp.failure(f"expected 500, got {resp.status_code}")
            else:
                resp.success()
