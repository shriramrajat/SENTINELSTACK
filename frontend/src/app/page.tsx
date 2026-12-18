"use client";

import { Activity, AlertCircle, Clock, Cpu, Server, ShieldAlert, Zap } from "lucide-react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { MetricCard } from "@/components/shared/MetricCard";
import { PageHeader } from "@/components/shared/PageHeader";
import { EmptyState, ErrorBanner, LoadingGrid } from "@/components/shared/StateFeedback";
import { StatusBadge } from "@/components/shared/StatusBadge";
import { useAuth } from "@/hooks/use-auth";
import {
  useDashboardSummary,
  useGatewayHealth,
  useGatewayUpstreams,
  useIncidents,
  useSystemStatus,
  useTrafficAnalytics,
} from "@/hooks/use-gateway-queries";
import { formatMs, formatNumber, formatPercent, formatTimestamp } from "@/lib/utils";

export default function OverviewPage() {
  const { isAdmin } = useAuth();
  const health = useGatewayHealth();
  const sysStatus = useSystemStatus();
  const summary = useDashboardSummary(60);
  const incidents = useIncidents(6);
  const upstreams = useGatewayUpstreams();
  const analytics = useTrafficAnalytics(60);

  const isLoading = health.isLoading || summary.isLoading;
  const gatewayStatus = health.data?.status === "active" ? "Active" : "Unreachable";
  const rps = summary.data ? (summary.data.rpm / 60).toFixed(2) : "0.00";

  const statusDistData = analytics.data
    ? [
        { class: "2xx", count: analytics.data.status_distribution["2xx"] },
        { class: "3xx", count: analytics.data.status_distribution["3xx"] },
        { class: "4xx", count: analytics.data.status_distribution["4xx"] },
        { class: "5xx", count: analytics.data.status_distribution["5xx"] },
      ]
    : [];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Overview"
        description="Gateway health, traffic throughput, upstream resilience, and recent operational incidents."
        freshness="Live"
      />

      {health.isError ? (
        <ErrorBanner
          title="Gateway health check failed"
          message={health.error.message}
          onRetry={() => void health.refetch()}
        />
      ) : null}

      {isLoading ? (
        <LoadingGrid cards={4} />
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <MetricCard
            label="Gateway Status"
            value={gatewayStatus}
            subtext={`env: ${health.data?.env ?? "unknown"} • AI ${sysStatus.data?.ai_available ? "enabled" : "unavailable"}`}
            icon={<Activity className="h-4 w-4" />}
            tone={gatewayStatus === "Active" ? "success" : "danger"}
          />
          <MetricCard
            label="Requests (60m)"
            value={formatNumber(summary.data?.total_requests ?? 0)}
            subtext={`${rps} req/s • ${summary.data?.rpm ?? 0} rpm (sampled 60m)`}
            icon={<Zap className="h-4 w-4" />}
          />
          <MetricCard
            label="Error Rate"
            value={formatPercent(summary.data?.error_rate_percent ?? 0)}
            subtext={`Avg latency: ${formatMs(summary.data?.avg_latency_ms ?? 0)}${analytics.data ? ` • p95: ${formatMs(analytics.data.summary.p95_latency_ms)}` : ""}`}
            icon={<AlertCircle className="h-4 w-4" />}
            tone={(summary.data?.error_rate_percent ?? 0) > 5 ? "danger" : "default"}
          />
          <MetricCard
            label="Upstream Instances"
            value={
              isAdmin && upstreams.data
                ? `${upstreams.data.summary.healthy_instances} / ${upstreams.data.summary.total_instances}`
                : "Admin Only"
            }
            subtext={
              isAdmin && upstreams.data
                ? `${upstreams.data.summary.unhealthy_instances} unhealthy • ${upstreams.data.summary.open_circuit_breakers} open CBs`
                : "Sign in as admin for live pool telemetry"
            }
            icon={<Server className="h-4 w-4" />}
            tone={
              upstreams.data && upstreams.data.summary.open_circuit_breakers > 0
                ? "warning"
                : "default"
            }
          />
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <div className="flex items-center justify-between">
              <div>
                <CardTitle>Traffic Trend (60m)</CardTitle>
                <CardDescription>
                  {isAdmin
                    ? "Minute-bucketed request and error counts from RequestLog"
                    : "Sign in as admin to view request time-series analytics"}
                </CardDescription>
              </div>
              <StatusBadge status={isAdmin ? "Sampled" : "Restricted"} />
            </div>
          </CardHeader>
          <CardContent className="h-64">
            {!isAdmin ? (
              <EmptyState
                title="Admin session required for traffic chart"
                description="Sign in with an administrator account to inspect /admin/gateway/analytics."
              />
            ) : analytics.data && analytics.data.timeseries.length > 0 ? (
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={analytics.data.timeseries}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                  <XAxis
                    dataKey="time"
                    stroke="#64748b"
                    fontSize={11}
                    tickFormatter={(v: string) => v.slice(11, 16)}
                  />
                  <YAxis stroke="#64748b" fontSize={11} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: "#0f172a",
                      borderColor: "#334155",
                      fontSize: "12px",
                    }}
                  />
                  <Area
                    type="monotone"
                    dataKey="requests"
                    stroke="#38bdf8"
                    fill="#38bdf8"
                    fillOpacity={0.15}
                    name="Requests"
                  />
                  <Area
                    type="monotone"
                    dataKey="errors"
                    stroke="#ef4444"
                    fill="#ef4444"
                    fillOpacity={0.15}
                    name="Errors"
                  />
                </AreaChart>
              </ResponsiveContainer>
            ) : (
              <EmptyState
                title="No traffic recorded in window"
                description="Send requests through the gateway to populate real request time-series data."
              />
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Status Distribution</CardTitle>
            <CardDescription>HTTP status classes across logged requests</CardDescription>
          </CardHeader>
          <CardContent className="h-64">
            {!isAdmin ? (
              <EmptyState
                title="Admin session required"
                description="Status distribution is exposed via /admin/gateway/analytics."
              />
            ) : statusDistData.some((d) => d.count > 0) ? (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={statusDistData}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                  <XAxis dataKey="class" stroke="#64748b" fontSize={11} />
                  <YAxis stroke="#64748b" fontSize={11} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: "#0f172a",
                      borderColor: "#334155",
                      fontSize: "12px",
                    }}
                  />
                  <Bar dataKey="count" fill="#38bdf8" radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            ) : (
              <EmptyState
                title="No status samples yet"
                description="Status distribution appears once requests are logged."
              />
            )}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <div className="flex items-center justify-between">
            <div>
              <CardTitle>Recent Gateway Incidents & Events</CardTitle>
              <CardDescription>Historical and active incidents from /stats/incidents</CardDescription>
            </div>
            <Clock className="h-4 w-4 text-slate-400" />
          </div>
        </CardHeader>
        <CardContent>
          {incidents.isError ? (
            <ErrorBanner message={incidents.error.message} onRetry={() => void incidents.refetch()} />
          ) : !incidents.data || incidents.data.incidents.length === 0 ? (
            <EmptyState
              title="No recent incidents"
              description="No latency or error-rate incidents have been recorded by the aggregation worker."
            />
          ) : (
            <div className="divide-y divide-slate-800/80">
              {incidents.data.incidents.map((inc) => (
                <div
                  key={String(inc.id)}
                  className="flex flex-col justify-between gap-2 py-3 sm:flex-row sm:items-center"
                >
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <ShieldAlert className="h-4 w-4 text-amber-400" />
                      <span className="text-sm font-medium text-slate-200">{inc.description}</span>
                      <StatusBadge status={inc.severity} />
                    </div>
                    {inc.ai_summary ? (
                      <p className="text-xs text-slate-400">{inc.ai_summary}</p>
                    ) : null}
                  </div>
                  <div className="flex items-center gap-2 text-xs text-slate-400">
                    <Cpu className="h-3.5 w-3.5" />
                    <span>{formatTimestamp(inc.start_time)}</span>
                    <StatusBadge status={inc.status} />
                  </div>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
