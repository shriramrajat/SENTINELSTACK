"use client";

import { useMemo, useState } from "react";
import { ArrowUpDown, Lock, Search } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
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
import { useGatewayRoutes } from "@/hooks/use-gateway-queries";
import type { GatewayRoute } from "@/lib/api/schemas";

export default function RoutesPage() {
  const { isAdmin } = useAuth();
  const routesQuery = useGatewayRoutes();
  const [search, setSearch] = useState("");
  const [methodFilter, setMethodFilter] = useState("ALL");
  const [statusFilter, setStatusFilter] = useState("ALL");
  const [sortBy, setSortBy] = useState<"id" | "path_prefix" | "upstream_id">("path_prefix");
  const [selected, setSelected] = useState<GatewayRoute | null>(null);

  const filtered = useMemo(() => {
    const list = routesQuery.data?.routes ?? [];
    return list
      .filter((r) => {
        if (methodFilter !== "ALL" && !r.methods.includes(methodFilter)) return false;
        if (statusFilter === "ENABLED" && !r.enabled) return false;
        if (statusFilter === "DISABLED" && r.enabled) return false;
        if (search.trim()) {
          const q = search.toLowerCase();
          return (
            r.id.toLowerCase().includes(q) ||
            r.path_prefix.toLowerCase().includes(q) ||
            r.upstream_id.toLowerCase().includes(q)
          );
        }
        return true;
      })
      .sort((a, b) => a[sortBy].localeCompare(b[sortBy]));
  }, [routesQuery.data, search, methodFilter, statusFilter, sortBy]);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Routes"
        description="Configured reverse-proxy routes, path rewrites, timeouts, and retry policies."
        freshness="Read-Only"
      />

      {!isAdmin ? (
        <AdminAuthRequired resource="configured gateway routes" />
      ) : routesQuery.isLoading ? (
        <LoadingGrid cards={4} />
      ) : routesQuery.isError ? (
        <ErrorBanner message={routesQuery.error.message} onRetry={() => void routesQuery.refetch()} />
      ) : (
        <>
          <div className="flex items-center gap-2 rounded-md border border-slate-800 bg-slate-900/60 px-3 py-2 text-xs text-slate-300">
            <Lock className="h-3.5 w-3.5 shrink-0 text-sky-400" />
            <span>
              Routes are immutable at runtime and controlled via <code>PROXY_ROUTES</code>{" "}
              environment configuration.
            </span>
          </div>

          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <div className="relative flex-1">
              <Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
              <Input
                aria-label="Search routes"
                placeholder="Search route ID, path, or upstream..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="pl-9"
              />
            </div>
            <Select
              aria-label="Filter by HTTP method"
              value={methodFilter}
              onChange={(e) => setMethodFilter(e.target.value)}
            >
              <option value="ALL">All Methods</option>
              <option value="GET">GET</option>
              <option value="POST">POST</option>
              <option value="PUT">PUT</option>
              <option value="PATCH">PATCH</option>
              <option value="DELETE">DELETE</option>
            </Select>
            <Select
              aria-label="Filter by route status"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
            >
              <option value="ALL">All States</option>
              <option value="ENABLED">Enabled</option>
              <option value="DISABLED">Disabled</option>
            </Select>
            <Select
              aria-label="Sort routes"
              value={sortBy}
              onChange={(e) => setSortBy(e.target.value as "id" | "path_prefix" | "upstream_id")}
            >
              <option value="path_prefix">Sort: Path</option>
              <option value="id">Sort: Route ID</option>
              <option value="upstream_id">Sort: Upstream</option>
            </Select>
          </div>

          {filtered.length === 0 ? (
            <EmptyState
              title="No matching routes"
              description="No configured routes matched your current search or filter criteria."
            />
          ) : (
            <div className="grid gap-6 lg:grid-cols-3">
              <Card className={selected ? "lg:col-span-2" : "lg:col-span-3"}>
                <CardContent className="p-0">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Route ID</TableHead>
                        <TableHead>
                          <span className="inline-flex items-center gap-1">
                            Path Prefix <ArrowUpDown className="h-3 w-3" />
                          </span>
                        </TableHead>
                        <TableHead>Methods</TableHead>
                        <TableHead>Upstream</TableHead>
                        <TableHead>Rewrite</TableHead>
                        <TableHead>State</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {filtered.map((route) => (
                        <TableRow
                          key={route.id}
                          onClick={() => setSelected(route)}
                          className="cursor-pointer"
                        >
                          <TableCell className="font-mono text-xs text-sky-300">{route.id}</TableCell>
                          <TableCell className="font-mono text-xs">{route.path_prefix}</TableCell>
                          <TableCell>
                            <div className="flex flex-wrap gap-1">
                              {route.methods.map((m) => (
                                <Badge key={m} variant="neutral">
                                  {m}
                                </Badge>
                              ))}
                            </div>
                          </TableCell>
                          <TableCell className="text-xs">{route.upstream_id}</TableCell>
                          <TableCell className="font-mono text-xs text-slate-400">
                            {route.rewrite_prefix ?? "—"}
                          </TableCell>
                          <TableCell>
                            <StatusBadge status={route.enabled ? "Enabled" : "Disabled"} />
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </CardContent>
              </Card>

              {selected ? (
                <Card>
                  <CardHeader>
                    <CardTitle>{selected.id}</CardTitle>
                    <CardDescription>Route configuration details</CardDescription>
                  </CardHeader>
                  <CardContent className="space-y-3 text-xs">
                    <div className="flex justify-between border-b border-slate-800 pb-2">
                      <span className="text-slate-400">Path Pattern</span>
                      <span className="font-mono text-slate-200">{selected.path_prefix}</span>
                    </div>
                    <div className="flex justify-between border-b border-slate-800 pb-2">
                      <span className="text-slate-400">Rewrite Prefix</span>
                      <span className="font-mono text-slate-200">{selected.rewrite_prefix ?? "None"}</span>
                    </div>
                    <div className="flex justify-between border-b border-slate-800 pb-2">
                      <span className="text-slate-400">Upstream Service</span>
                      <span className="text-slate-200">{selected.upstream_id}</span>
                    </div>
                    <div className="flex justify-between border-b border-slate-800 pb-2">
                      <span className="text-slate-400">Timeout Override</span>
                      <span className="text-slate-200">
                        {selected.timeout_seconds ? `${selected.timeout_seconds}s` : "Global default"}
                      </span>
                    </div>
                    <div className="flex justify-between border-b border-slate-800 pb-2">
                      <span className="text-slate-400">Require Auth</span>
                      <span className="text-slate-200">{selected.require_auth ? "Yes" : "No"}</span>
                    </div>
                    <div className="flex justify-between border-b border-slate-800 pb-2">
                      <span className="text-slate-400">Max Retries</span>
                      <span className="text-slate-200">{selected.max_retries}</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-slate-400">Retry Methods</span>
                      <span className="font-mono text-slate-200">
                        {selected.retry_methods.join(", ")}
                      </span>
                    </div>
                  </CardContent>
                </Card>
              ) : null}
            </div>
          )}
        </>
      )}
    </div>
  );
}
