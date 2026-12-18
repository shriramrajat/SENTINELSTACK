"use client";

import { useState } from "react";
import { ChevronLeft, ChevronRight, Search } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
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
import { useAuth } from "@/hooks/use-auth";
import { useRequestLogs } from "@/hooks/use-gateway-queries";
import type { RequestLogItem } from "@/lib/api/schemas";
import { formatMs, formatTimestamp } from "@/lib/utils";

const PAGE_SIZE = 25;

export default function RequestLogsPage() {
  const { isAdmin } = useAuth();
  const [search, setSearch] = useState("");
  const [method, setMethod] = useState("ALL");
  const [statusClass, setStatusClass] = useState("ALL");
  const [minutes, setMinutes] = useState(60);
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<RequestLogItem | null>(null);

  const logsQuery = useRequestLogs({
    limit: PAGE_SIZE,
    offset,
    minutes,
    method,
    statusClass,
    q: search,
  });

  const total = logsQuery.data?.total ?? 0;
  const items = logsQuery.data?.items ?? [];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Request Logs"
        description="Sanitized HTTP request audit trail from PostgreSQL RequestLog (no tokens or sensitive headers)."
        freshness="Historical"
      />

      {!isAdmin ? (
        <AdminAuthRequired resource="request logs" />
      ) : (
        <>
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <div className="relative flex-1">
              <Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
              <Input
                aria-label="Search request logs"
                placeholder="Filter by path or request_id..."
                value={search}
                onChange={(e) => {
                  setOffset(0);
                  setSearch(e.target.value);
                }}
                className="pl-9"
              />
            </div>
            <Select
              aria-label="Filter logs by method"
              value={method}
              onChange={(e) => {
                setOffset(0);
                setMethod(e.target.value);
              }}
            >
              <option value="ALL">All Methods</option>
              <option value="GET">GET</option>
              <option value="POST">POST</option>
              <option value="PUT">PUT</option>
              <option value="PATCH">PATCH</option>
              <option value="DELETE">DELETE</option>
            </Select>
            <Select
              aria-label="Filter logs by status class"
              value={statusClass}
              onChange={(e) => {
                setOffset(0);
                setStatusClass(e.target.value);
              }}
            >
              <option value="ALL">All Statuses</option>
              <option value="2xx">2xx</option>
              <option value="3xx">3xx</option>
              <option value="4xx">4xx</option>
              <option value="5xx">5xx</option>
            </Select>
            <Select
              aria-label="Filter logs by time range"
              value={String(minutes)}
              onChange={(e) => {
                setOffset(0);
                setMinutes(Number(e.target.value));
              }}
            >
              <option value="15">Last 15m</option>
              <option value="60">Last 60m</option>
              <option value="360">Last 6h</option>
              <option value="1440">Last 24h</option>
            </Select>
          </div>

          {logsQuery.isLoading ? (
            <LoadingGrid cards={4} />
          ) : logsQuery.isError ? (
            <ErrorBanner
              message={logsQuery.error.message}
              onRetry={() => void logsQuery.refetch()}
            />
          ) : items.length === 0 ? (
            <EmptyState
              title="No matching request logs"
              description="No logged requests matched your current filters in this time window."
            />
          ) : (
            <div className="grid gap-6 lg:grid-cols-3">
              <Card className={selected ? "lg:col-span-2" : "lg:col-span-3"}>
                <CardContent className="p-0">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Timestamp</TableHead>
                        <TableHead>Method</TableHead>
                        <TableHead>Path</TableHead>
                        <TableHead>Status</TableHead>
                        <TableHead>Latency</TableHead>
                        <TableHead>Request ID</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {items.map((item) => (
                        <TableRow
                          key={String(item.id)}
                          onClick={() => setSelected(item)}
                          className="cursor-pointer"
                        >
                          <TableCell className="text-xs text-slate-400">
                            {formatTimestamp(item.timestamp)}
                          </TableCell>
                          <TableCell>
                            <Badge variant="neutral">{item.method}</Badge>
                          </TableCell>
                          <TableCell className="max-w-[220px] truncate font-mono text-xs">
                            {item.path}
                          </TableCell>
                          <TableCell>
                            <Badge
                              variant={
                                item.status_code >= 500
                                  ? "danger"
                                  : item.status_code >= 400
                                    ? "warning"
                                    : "success"
                              }
                            >
                              {item.status_code}
                            </Badge>
                          </TableCell>
                          <TableCell className="font-mono text-xs">
                            {formatMs(item.latency_ms)}
                          </TableCell>
                          <TableCell className="max-w-[140px] truncate font-mono text-xs text-slate-400">
                            {item.request_id}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </CardContent>

                <div className="flex items-center justify-between border-t border-slate-800 px-4 py-3 text-xs text-slate-400">
                  <span>
                    Showing {offset + 1}–{Math.min(offset + items.length, total)} of {total}
                  </span>
                  <div className="flex gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={offset === 0}
                      onClick={() => setOffset((o) => Math.max(0, o - PAGE_SIZE))}
                    >
                      <ChevronLeft className="h-3.5 w-3.5" />
                      Prev
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={offset + PAGE_SIZE >= total}
                      onClick={() => setOffset((o) => o + PAGE_SIZE)}
                    >
                      Next
                      <ChevronRight className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>
              </Card>

              {selected ? (
                <Card>
                  <CardHeader>
                    <CardTitle>Log Entry Details</CardTitle>
                    <CardDescription>{selected.request_id}</CardDescription>
                  </CardHeader>
                  <CardContent className="space-y-3 text-xs">
                    <div className="flex justify-between border-b border-slate-800 pb-2">
                      <span className="text-slate-400">Timestamp</span>
                      <span className="text-slate-200">{formatTimestamp(selected.timestamp)}</span>
                    </div>
                    <div className="flex justify-between border-b border-slate-800 pb-2">
                      <span className="text-slate-400">Method & Path</span>
                      <span className="font-mono text-slate-200">
                        {selected.method} {selected.path}
                      </span>
                    </div>
                    <div className="flex justify-between border-b border-slate-800 pb-2">
                      <span className="text-slate-400">Status Code</span>
                      <span className="font-mono text-slate-200">{selected.status_code}</span>
                    </div>
                    <div className="flex justify-between border-b border-slate-800 pb-2">
                      <span className="text-slate-400">Latency</span>
                      <span className="font-mono text-slate-200">
                        {formatMs(selected.latency_ms)}
                      </span>
                    </div>
                    <div className="flex justify-between border-b border-slate-800 pb-2">
                      <span className="text-slate-400">Client IP</span>
                      <span className="font-mono text-slate-200">{selected.client_ip ?? "—"}</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-slate-400">User ID</span>
                      <span className="font-mono text-slate-200">{selected.user_id ?? "anonymous"}</span>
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
