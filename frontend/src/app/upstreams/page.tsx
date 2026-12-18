"use client";

import { useMemo, useState } from "react";
import { Server } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import { PageHeader } from "@/components/shared/PageHeader";
import {
  AdminAuthRequired,
  EmptyState,
  ErrorBanner,
  LoadingGrid,
} from "@/components/shared/StateFeedback";
import { StatusBadge } from "@/components/shared/StatusBadge";
import { useAuth } from "@/hooks/use-auth";
import { useGatewayUpstreams } from "@/hooks/use-gateway-queries";

export default function UpstreamsPage() {
  const { isAdmin } = useAuth();
  const upstreamsQuery = useGatewayUpstreams();
  const [poolFilter, setPoolFilter] = useState("ALL");
  const [healthFilter, setHealthFilter] = useState("ALL");

  const pools = useMemo(() => {
    const list = upstreamsQuery.data?.upstreams ?? [];
    return list.filter((p) => poolFilter === "ALL" || p.id === poolFilter);
  }, [upstreamsQuery.data, poolFilter]);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Upstreams"
        description="Upstream service pools, instance health, weights, and circuit-breaker states."
        freshness="Live"
      />

      {!isAdmin ? (
        <AdminAuthRequired resource="upstream pools and instance health" />
      ) : upstreamsQuery.isLoading ? (
        <LoadingGrid cards={4} />
      ) : upstreamsQuery.isError ? (
        <ErrorBanner
          message={upstreamsQuery.error.message}
          onRetry={() => void upstreamsQuery.refetch()}
        />
      ) : (
        <>
          <div className="flex flex-wrap gap-3">
            <Select
              aria-label="Filter by upstream pool"
              value={poolFilter}
              onChange={(e) => setPoolFilter(e.target.value)}
            >
              <option value="ALL">All Upstream Pools</option>
              {(upstreamsQuery.data?.upstreams ?? []).map((p) => (
                <option key={p.id} value={p.id}>
                  {p.id}
                </option>
              ))}
            </Select>
            <Select
              aria-label="Filter by health state"
              value={healthFilter}
              onChange={(e) => setHealthFilter(e.target.value)}
            >
              <option value="ALL">All Health States</option>
              <option value="HEALTHY">Healthy Only</option>
              <option value="UNHEALTHY">Unhealthy Only</option>
            </Select>
          </div>

          {pools.length === 0 ? (
            <EmptyState
              title="No upstream pools configured"
              description="Configure PROXY_UPSTREAMS in the gateway environment to monitor instances."
            />
          ) : (
            <div className="space-y-6">
              {pools.map((pool) => {
                const visibleInstances = pool.instances.filter((inst) => {
                  if (healthFilter === "HEALTHY") return inst.enabled && inst.healthy;
                  if (healthFilter === "UNHEALTHY") return !inst.enabled || !inst.healthy;
                  return true;
                });

                return (
                  <Card key={pool.id}>
                    <CardHeader>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <Server className="h-4 w-4 text-sky-400" />
                          <CardTitle>{pool.id}</CardTitle>
                          <Badge variant="info">{pool.load_balancing}</Badge>
                        </div>
                        <CardDescription>
                          {pool.health_check?.enabled
                            ? `Active health check: ${pool.health_check.path} every ${pool.health_check.interval_seconds}s`
                            : "Active health checks disabled"}
                        </CardDescription>
                      </div>
                    </CardHeader>
                    <CardContent>
                      {visibleInstances.length === 0 ? (
                        <p className="text-xs text-slate-400">
                          No instances match the selected health filter.
                        </p>
                      ) : (
                        <div className="grid gap-4 md:grid-cols-2">
                          {visibleInstances.map((inst) => (
                            <div
                              key={inst.id}
                              className="rounded-md border border-slate-800 bg-slate-950/60 p-4"
                            >
                              <div className="flex items-center justify-between gap-2">
                                <div>
                                  <span className="font-mono text-sm font-medium text-slate-100">
                                    {inst.id}
                                  </span>
                                  <p className="font-mono text-xs text-slate-400">{inst.base_url}</p>
                                </div>
                                <div className="flex items-center gap-1.5">
                                  <StatusBadge status={inst.healthy ? "Healthy" : "Unhealthy"} />
                                  <StatusBadge status={inst.circuit_breaker.state} />
                                </div>
                              </div>

                              <div className="mt-3 grid grid-cols-3 gap-2 border-t border-slate-800/80 pt-3 text-xs">
                                <div>
                                  <span className="block text-slate-500">Weight</span>
                                  <span className="font-medium text-slate-200">{inst.weight}</span>
                                </div>
                                <div>
                                  <span className="block text-slate-500">Enabled</span>
                                  <span className="font-medium text-slate-200">
                                    {inst.enabled ? "Yes" : "No"}
                                  </span>
                                </div>
                                <div>
                                  <span className="block text-slate-500">HC Failures</span>
                                  <span className="font-medium text-slate-200">
                                    {inst.consecutive_health_failures}
                                  </span>
                                </div>
                              </div>

                              {inst.last_error ? (
                                <p className="mt-2 rounded bg-red-950/40 px-2 py-1 text-[11px] text-red-300">
                                  Last error: {inst.last_error}
                                </p>
                              ) : null}
                            </div>
                          ))}
                        </div>
                      )}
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
