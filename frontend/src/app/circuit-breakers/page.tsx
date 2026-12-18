"use client";

import { Lock } from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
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

export default function CircuitBreakersPage() {
  const { isAdmin } = useAuth();
  const upstreamsQuery = useGatewayUpstreams();
  const pools = upstreamsQuery.data?.upstreams ?? [];

  const rows = pools.flatMap((pool) =>
    pool.instances.map((inst) => ({
      upstreamId: pool.id,
      cbConfig: pool.circuit_breaker_config,
      instance: inst,
    }))
  );

  return (
    <div className="space-y-6">
      <PageHeader
        title="Circuit Breakers"
        description="Per-instance circuit breaker states (CLOSED, OPEN, HALF_OPEN) and historical transitions."
        freshness="Live"
      />

      {!isAdmin ? (
        <AdminAuthRequired resource="per-instance circuit-breaker state" />
      ) : upstreamsQuery.isLoading ? (
        <LoadingGrid cards={3} />
      ) : upstreamsQuery.isError ? (
        <ErrorBanner
          message={upstreamsQuery.error.message}
          onRetry={() => void upstreamsQuery.refetch()}
        />
      ) : rows.length === 0 ? (
        <EmptyState
          title="No circuit breakers registered"
          description="Circuit breakers are created automatically for each configured upstream instance."
        />
      ) : (
        <>
          <div className="flex items-center gap-2 rounded-md border border-slate-800 bg-slate-900/60 px-3 py-2 text-xs text-slate-300">
            <Lock className="h-3.5 w-3.5 shrink-0 text-sky-400" />
            <span>
              Manual circuit-breaker state overrides are disabled; transitions are driven
              automatically by transport/502–504 failures and recovery probes.
            </span>
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Instance Breakers</CardTitle>
              <CardDescription>
                Current state is live per worker; transition counts are cumulative since startup.
              </CardDescription>
            </CardHeader>
            <CardContent className="p-0">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Upstream</TableHead>
                    <TableHead>Instance</TableHead>
                    <TableHead>Current State</TableHead>
                    <TableHead>Consecutive Failures</TableHead>
                    <TableHead>Thresholds</TableHead>
                    <TableHead>Historical Transitions (O / HO / C)</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {rows.map(({ upstreamId, cbConfig, instance }) => (
                    <TableRow key={`${upstreamId}-${instance.id}`}>
                      <TableCell className="text-xs text-slate-300">{upstreamId}</TableCell>
                      <TableCell className="font-mono text-xs text-sky-300">{instance.id}</TableCell>
                      <TableCell>
                        <StatusBadge status={instance.circuit_breaker.state} />
                      </TableCell>
                      <TableCell className="font-mono text-xs">
                        {instance.circuit_breaker.consecutive_failures} /{" "}
                        {cbConfig.failure_threshold}
                      </TableCell>
                      <TableCell className="text-xs text-slate-400">
                        {cbConfig.recovery_timeout_seconds}s cooldown •{" "}
                        {cbConfig.half_open_max_probes} probe(s)
                      </TableCell>
                      <TableCell className="font-mono text-xs text-slate-300">
                        {instance.circuit_breaker.transitions.open} /{" "}
                        {instance.circuit_breaker.transitions.half_open} /{" "}
                        {instance.circuit_breaker.transitions.closed}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
