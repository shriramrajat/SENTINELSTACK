"use client";

import { useState } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import { MetricCard } from "@/components/shared/MetricCard";
import { PageHeader } from "@/components/shared/PageHeader";
import {
  AdminAuthRequired,
  EmptyState,
  ErrorBanner,
  LoadingGrid,
} from "@/components/shared/StateFeedback";
import { useAuth } from "@/hooks/use-auth";
import { useTrafficAnalytics } from "@/hooks/use-gateway-queries";
import { formatMs, formatNumber, formatPercent } from "@/lib/utils";

export default function TrafficAnalyticsPage() {
  const { isAdmin } = useAuth();
  const [minutes, setMinutes] = useState(60);
  const analytics = useTrafficAnalytics(minutes);

  const statusData = analytics.data
    ? [
        { name: "2xx", count: analytics.data.status_distribution["2xx"] },
        { name: "3xx", count: analytics.data.status_distribution["3xx"] },
        { name: "4xx", count: analytics.data.status_distribution["4xx"] },
        { name: "5xx", count: analytics.data.status_distribution["5xx"] },
      ]
    : [];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Traffic Analytics"
        description="Request volume, error rates, p50/p95/p99 latency percentiles, and HTTP status breakdown."
        freshness="Sampled"
        actions={
          <Select
            aria-label="Select analytics time window"
            value={String(minutes)}
            onChange={(e) => setMinutes(Number(e.target.value))}
          >
            <option value="15">Last 15 minutes</option>
            <option value="60">Last 60 minutes</option>
            <option value="360">Last 6 hours</option>
            <option value="1440">Last 24 hours</option>
          </Select>
        }
      />

      {!isAdmin ? (
        <AdminAuthRequired resource="traffic analytics and latency percentiles" />
      ) : analytics.isLoading ? (
        <LoadingGrid cards={4} />
      ) : analytics.isError ? (
        <ErrorBanner message={analytics.error.message} onRetry={() => void analytics.refetch()} />
      ) : !analytics.data ? null : (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
            <MetricCard
              label="Total Requests"
              value={formatNumber(analytics.data.summary.total_requests)}
              subtext={`${analytics.data.summary.rps} req/s • ${analytics.data.summary.rpm} rpm`}
            />
            <MetricCard
              label="Error Rate"
              value={formatPercent(analytics.data.summary.error_rate_percent)}
              subtext={`${analytics.data.summary.error_count} errors (>=400)`}
              tone={analytics.data.summary.error_rate_percent > 5 ? "danger" : "default"}
            />
            <MetricCard
              label="p50 Latency"
              value={formatMs(analytics.data.summary.p50_latency_ms)}
              subtext={`Avg: ${formatMs(analytics.data.summary.avg_latency_ms)}`}
            />
            <MetricCard
              label="p95 Latency"
              value={formatMs(analytics.data.summary.p95_latency_ms)}
              subtext={`Source: ${analytics.data.data_source}`}
            />
            <MetricCard
              label="p99 Latency"
              value={formatMs(analytics.data.summary.p99_latency_ms)}
              subtext={`Window: ${analytics.data.window_minutes}m`}
            />
          </div>

          {analytics.data.timeseries.length === 0 ? (
            <EmptyState
              title="No traffic in selected window"
              description="Adjust the time range or send requests through the gateway."
            />
          ) : (
            <div className="grid gap-6 lg:grid-cols-2">
              <Card>
                <CardHeader>
                  <CardTitle>Request & Error Volume</CardTitle>
                  <CardDescription>Requests per minute vs errors (&gt;= 400)</CardDescription>
                </CardHeader>
                <CardContent className="h-64">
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
                      />
                      <Area
                        type="monotone"
                        dataKey="errors"
                        stroke="#ef4444"
                        fill="#ef4444"
                        fillOpacity={0.15}
                      />
                    </AreaChart>
                  </ResponsiveContainer>
                </CardContent>
              </Card>

              <Card>
                <CardHeader>
                  <CardTitle>Average Latency Trend (ms)</CardTitle>
                  <CardDescription>Per-minute average latency from RequestLog</CardDescription>
                </CardHeader>
                <CardContent className="h-64">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={analytics.data.timeseries}>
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
                      <Line
                        type="monotone"
                        dataKey="avg_latency_ms"
                        stroke="#22c55e"
                        dot={false}
                        strokeWidth={2}
                        name="Avg Latency (ms)"
                      />
                    </LineChart>
                  </ResponsiveContainer>
                </CardContent>
              </Card>

              <Card className="lg:col-span-2">
                <CardHeader>
                  <CardTitle>HTTP Status Class Distribution</CardTitle>
                  <CardDescription>Aggregated 2xx, 3xx, 4xx, and 5xx counts</CardDescription>
                </CardHeader>
                <CardContent className="h-56">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={statusData}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                      <XAxis dataKey="name" stroke="#64748b" fontSize={11} />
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
                </CardContent>
              </Card>
            </div>
          )}
        </>
      )}
    </div>
  );
}
