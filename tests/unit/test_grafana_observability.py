"""Validation tests for Phase 10 Grafana Cloud dashboard, alerts, and Alloy configs."""
import json
from pathlib import Path
import re
import yaml

import sentinelstack.monitoring.metrics as metrics_mod  # noqa: F401
from prometheus_client import REGISTRY

ROOT = Path(__file__).resolve().parents[2]


def _known_metric_sample_names() -> set[str]:
    names: set[str] = set()
    for mf in REGISTRY.collect():
        names.add(mf.name)
        names.add(f"{mf.name}_total")
        names.add(f"{mf.name}_bucket")
        names.add(f"{mf.name}_count")
        names.add(f"{mf.name}_sum")
    return names


class TestGrafanaObservabilityAssets:
    def test_dashboard_json_valid_and_uses_only_real_metrics(self):
        dash_path = ROOT / "infra" / "grafana" / "dashboards" / "sentinelstack-overview.json"
        data = json.loads(dash_path.read_text(encoding="utf-8"))
        assert data["uid"] == "sentinelstack-gateway-overview"
        known = _known_metric_sample_names()

        exprs = [
            t["expr"]
            for p in data["panels"]
            for t in p.get("targets", [])
            if "expr" in t
        ]
        assert len(exprs) >= 15

        metric_token_re = re.compile(
            r"\b((?:http|rate_limit|redis_circuit_breaker|log|aggregation|worker|system|gateway)_[a-z0-9_]+)\b"
        )
        for expr in exprs:
            referenced = set(metric_token_re.findall(expr))
            assert referenced, f"Expected known metric in PromQL: {expr}"
            missing = referenced - known
            assert not missing, f"Unknown metric(s) {missing} in PromQL: {expr}"

    def test_alert_rules_yaml_valid_and_uses_real_metrics(self):
        alert_path = ROOT / "infra" / "grafana" / "alerts" / "sentinelstack-alerts.yml"
        data = yaml.safe_load(alert_path.read_text(encoding="utf-8"))
        rules = data["groups"][0]["rules"]
        assert len(rules) == 6
        known = _known_metric_sample_names()
        metric_token_re = re.compile(
            r"\b((?:http|rate_limit|redis_circuit_breaker|log|aggregation|worker|system|gateway)_[a-z0-9_]+)\b"
        )
        for rule in rules:
            assert rule["for"] == "5m"
            referenced = set(metric_token_re.findall(rule["expr"]))
            assert referenced
            assert not (referenced - known)

    def test_alloy_config_uses_env_vars_and_no_hardcoded_secrets(self):
        alloy_path = ROOT / "infra" / "grafana" / "alloy" / "config.alloy"
        text = alloy_path.read_text(encoding="utf-8")
        assert 'sys.env("METRICS_AUTH_TOKEN")' in text
        assert 'sys.env("GRAFANA_CLOUD_PROMETHEUS_PUSH_URL")' in text
        assert 'sys.env("GRAFANA_CLOUD_PROMETHEUS_USER")' in text
        assert 'sys.env("GRAFANA_CLOUD_API_TOKEN")' in text
        assert "glc_" not in text

    def test_provisioning_yaml_is_valid(self):
        prov_path = ROOT / "infra" / "grafana" / "provisioning" / "dashboards" / "dashboards.yml"
        data = yaml.safe_load(prov_path.read_text(encoding="utf-8"))
        assert data["providers"][0]["name"] == "SentinelStack"
