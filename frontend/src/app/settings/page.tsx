"use client";

import { Lock } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { PageHeader } from "@/components/shared/PageHeader";
import {
  AdminAuthRequired,
  ErrorBanner,
  LoadingGrid,
} from "@/components/shared/StateFeedback";
import { useAuth } from "@/hooks/use-auth";
import { useGatewaySettings } from "@/hooks/use-gateway-queries";

function SettingRow({
  name,
  value,
  source = "Environment (Read-Only)",
}: {
  name: string;
  value: string | number | boolean;
  source?: string;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 py-2.5 last:border-0">
      <div>
        <span className="font-mono text-xs text-slate-200">{name}</span>
        <span className="ml-2 text-[11px] text-slate-500">{source}</span>
      </div>
      <Badge variant="neutral" className="font-mono">
        {String(value)}
      </Badge>
    </div>
  );
}

export default function SettingsPage() {
  const { isAdmin } = useAuth();
  const settingsQuery = useGatewaySettings();

  return (
    <div className="space-y-6">
      <PageHeader
        title="Settings"
        description="Sanitized runtime configuration, pool limits, and security policies."
        freshness="Read-Only"
      />

      {!isAdmin ? (
        <AdminAuthRequired resource="gateway runtime settings" />
      ) : settingsQuery.isLoading ? (
        <LoadingGrid cards={3} />
      ) : settingsQuery.isError ? (
        <ErrorBanner
          message={settingsQuery.error.message}
          onRetry={() => void settingsQuery.refetch()}
        />
      ) : !settingsQuery.data ? null : (
        <>
          <div className="flex items-center gap-2 rounded-md border border-slate-800 bg-slate-900/60 px-3 py-2 text-xs text-slate-300">
            <Lock className="h-3.5 w-3.5 shrink-0 text-sky-400" />
            <span>
              {settingsQuery.data.capabilities.reason} Secrets (<code>SECRET_KEY</code>,{" "}
              <code>DATABASE_URL</code>, <code>REDIS_URL</code>, <code>OPENAI_API_KEY</code>) are
              never transmitted to the browser.
            </span>
          </div>

          <div className="grid gap-6 lg:grid-cols-2">
            <Card>
              <CardHeader>
                <CardTitle>Gateway & Security Policy</CardTitle>
                <CardDescription>Runtime identity, JWT, and Redis failure behavior</CardDescription>
              </CardHeader>
              <CardContent>
                <SettingRow name="APP_NAME" value={settingsQuery.data.runtime.app_name} />
                <SettingRow name="ENV" value={settingsQuery.data.runtime.env} />
                <SettingRow name="ALGORITHM" value={settingsQuery.data.runtime.algorithm} />
                <SettingRow
                  name="ACCESS_TOKEN_EXPIRE_MINUTES"
                  value={settingsQuery.data.runtime.access_token_expire_minutes}
                />
                <SettingRow
                  name="RATE_LIMIT_FAILURE_MODE"
                  value={settingsQuery.data.runtime.rate_limit_failure_mode}
                />
                <SettingRow
                  name="REDIS_CIRCUIT_BREAKER_SECONDS"
                  value={settingsQuery.data.runtime.redis_circuit_breaker_seconds}
                />
                <SettingRow
                  name="TRUST_FLY_CLIENT_IP"
                  value={settingsQuery.data.runtime.trust_fly_client_ip}
                />
                <SettingRow
                  name="TRUSTED_PROXIES_COUNT"
                  value={settingsQuery.data.runtime.trusted_proxies_count}
                  source="Derived (CIDRs redacted)"
                />
                <SettingRow
                  name="AI_CONFIGURED"
                  value={settingsQuery.data.runtime.ai_configured}
                  source="Boolean indicator only"
                />
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>HTTPX Pool & Timeout Configuration</CardTitle>
                <CardDescription>Phase 4 proxy connection pooling and timeouts</CardDescription>
              </CardHeader>
              <CardContent>
                <SettingRow
                  name="PROXY_MAX_CONNECTIONS"
                  value={settingsQuery.data.runtime.proxy_max_connections}
                />
                <SettingRow
                  name="PROXY_MAX_KEEPALIVE_CONNECTIONS"
                  value={settingsQuery.data.runtime.proxy_max_keepalive_connections}
                />
                <SettingRow
                  name="PROXY_KEEPALIVE_EXPIRY_SECONDS"
                  value={settingsQuery.data.runtime.proxy_keepalive_expiry_seconds}
                />
                <SettingRow
                  name="PROXY_CONNECT_TIMEOUT_SECONDS"
                  value={settingsQuery.data.runtime.proxy_connect_timeout_seconds}
                />
                <SettingRow
                  name="PROXY_READ_TIMEOUT_SECONDS"
                  value={settingsQuery.data.runtime.proxy_read_timeout_seconds}
                />
                <SettingRow
                  name="PROXY_WRITE_TIMEOUT_SECONDS"
                  value={settingsQuery.data.runtime.proxy_write_timeout_seconds}
                />
                <SettingRow
                  name="PROXY_POOL_TIMEOUT_SECONDS"
                  value={settingsQuery.data.runtime.proxy_pool_timeout_seconds}
                />
                <SettingRow
                  name="INCIDENT_THRESHOLD_LATENCY_MS"
                  value={settingsQuery.data.runtime.incident_threshold_latency_ms}
                />
                <SettingRow
                  name="INCIDENT_THRESHOLD_ERROR_RATE"
                  value={settingsQuery.data.runtime.incident_threshold_error_rate}
                />
              </CardContent>
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
