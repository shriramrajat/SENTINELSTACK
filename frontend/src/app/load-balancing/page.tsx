"use client";

import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { MetricCard } from "@/components/shared/MetricCard";
import { PageHeader } from "@/components/shared/PageHeader";
import {
  AdminAuthRequired,
  EmptyState,
  ErrorBanner,
  LoadingGrid,
} from "@/components/shared/StateFeedback";
import { useAuth } from "@/hooks/use-auth";
import { useGatewayUpstreams } from "@/hooks/use-gateway-queries";
import { formatNumber } from "@/lib/utils";

export default function LoadBalancingPage() {
  const { isAdmin } = useAuth();
  const upstreamsQuery = useGatewayUpstreams();

  const pools = upstreamsQuery.data?.upstreams ?? [];
  const totalRetries = pools.reduce((acc, p) => acc + p.metrics.retries_total, 0);
  const totalFailovers = pools.reduce((acc, p) => acc + p.metrics.failovers_total, 0);
  const totalNoHealthy = pools.reduce((acc, p) => acc + p.metrics.no_healthy_upstream_total, 0);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Load Balancing"
        description="Distribution strategies, instance weights, cumulative selection counters, retries, and failovers."
        freshness="Sampled"
      />

      {!isAdmin ? (
        <AdminAuthRequired resource="load balancing and failover counters" />
      ) : upstreamsQuery.isLoading ? (
        <LoadingGrid cards={3} />
      ) : upstreamsQuery.isError ? (
        <ErrorBanner
          message={upstreamsQuery.error.message}
          onRetry={() => void upstreamsQuery.refetch()}
        />
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-3">
            <MetricCard
              label="Cumulative Safe Retries"
              value={formatNumber(totalRetries)}
              subtext="gateway_proxy_retries_total (process-local)"
            />
            <MetricCard
              label="Cumulative Failovers"
              value={formatNumber(totalFailovers)}
              subtext="gateway_proxy_failovers_total (process-local)"
            />
            <MetricCard
              label="No Healthy Upstream (503)"
              value={formatNumber(totalNoHealthy)}
              subtext="gateway_no_healthy_upstream_total"
              tone={totalNoHealthy > 0 ? "warning" : "default"}
            />
          </div>

          {pools.length === 0 ? (
            <EmptyState
              title="No upstream pools available"
              description="Configure PROXY_UPSTREAMS to inspect load-balancing distribution."
            />
          ) : (
            <div className="space-y-6">
              {pools.map((pool) => {
                const chartData = pool.instances.map((inst) => ({
                  instance: inst.id,
                  selections: inst.metrics.lb_selections,
                  executed: inst.metrics.requests_executed,
                  weight: inst.weight,
                }));

                return (
                  <Card key={pool.id}>
                    <CardHeader>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <CardTitle>{pool.id}</CardTitle>
                          <CardDescription>
                            Cumulative selections & requests executed per instance (since worker start)
                          </CardDescription>
                        </div>
                        <Badge variant="info">{pool.load_balancing}</Badge>
                      </div>
                    </CardHeader>
                    <CardContent className="grid gap-6 lg:grid-cols-2">
                      <div className="h-56">
                        <ResponsiveContainer width="100%" height="100%">
                          <BarChart data={chartData}>
                            <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                            <XAxis dataKey="instance" stroke="#64748b" fontSize={11} />
                            <YAxis stroke="#64748b" fontSize={11} />
                            <Tooltip
                              contentStyle={{
                                backgroundColor: "#0f172a",
                                borderColor: "#334155",
                                fontSize: "12px",
                              }}
                            />
                            <Bar dataKey="selections" fill="#38bdf8" name="LB Selections" radius={[4, 4, 0, 0]} />
                            <Bar dataKey="executed" fill="#22c55e" name="Executed" radius={[4, 4, 0, 0]} />
                          </BarChart>
                        </ResponsiveContainer>
                      </div>

                      <div className="space-y-2">
                        {pool.instances.map((inst) => (
                          <div
                            key={inst.id}
                            className="flex items-center justify-between rounded-md border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs"
                          >
                            <div>
                              <span className="font-mono font-medium text-slate-200">{inst.id}</span>
                              <span className="ml-2 text-slate-400">weight={inst.weight}</span>
                            </div>
                            <div className="flex gap-4 font-mono text-slate-300">
                              <span>sel: {inst.metrics.lb_selections}</span>
                              <span>req: {inst.metrics.requests_executed}</span>
                            </div>
                          </div>
                        ))}
                      </div>
                    </CardContent>
                  </Card>
                );
              })}
            </div>
          )}
        </>
      )}
    </div>
  );
}
