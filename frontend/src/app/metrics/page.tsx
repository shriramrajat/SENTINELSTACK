"use client";

import { useMemo, useState } from "react";
import { Search } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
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
import { useCuratedMetrics } from "@/hooks/use-gateway-queries";

export default function MetricsPage() {
  const { isAdmin } = useAuth();
  const metricsQuery = useCuratedMetrics();
  const [search, setSearch] = useState("");

  const families = useMemo(() => {
    const list = metricsQuery.data?.metrics ?? [];
    if (!search.trim()) return list;
    const q = search.toLowerCase();
    return list.filter(
      (m) =>
        m.name.toLowerCase().includes(q) || m.documentation.toLowerCase().includes(q)
    );
  }, [metricsQuery.data, search]);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Metrics"
        description="Curated, bounded-cardinality gateway and upstream metrics via secured JSON API."
        freshness="Live"
      />

      {!isAdmin ? (
        <AdminAuthRequired resource="curated Prometheus gateway metrics" />
      ) : metricsQuery.isLoading ? (
        <LoadingGrid cards={3} />
      ) : metricsQuery.isError ? (
        <ErrorBanner
          message={metricsQuery.error.message}
          onRetry={() => void metricsQuery.refetch()}
        />
      ) : (
        <>
          <div className="relative max-w-md">
            <Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
            <Input
              aria-label="Search metric families"
              placeholder="Search metric name or description..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="pl-9"
            />
          </div>

          {families.length === 0 ? (
            <EmptyState
              title="No matching metrics"
              description="No curated metric families matched your search query."
            />
          ) : (
            <div className="space-y-4">
              {families.map((fam) => (
                <Card key={fam.name}>
                  <CardHeader>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <CardTitle className="font-mono text-sky-300">{fam.name}</CardTitle>
                      <Badge variant="info">{fam.type}</Badge>
                    </div>
                    <CardDescription>{fam.documentation}</CardDescription>
                  </CardHeader>
                  <CardContent className="p-0">
                    {fam.samples.length === 0 ? (
                      <p className="px-5 pb-4 text-xs text-slate-500">No samples recorded yet.</p>
                    ) : (
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead>Sample</TableHead>
                            <TableHead>Labels</TableHead>
                            <TableHead className="text-right">Value</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {fam.samples.slice(0, 25).map((s, idx) => (
                            <TableRow key={`${s.name}-${idx}`}>
                              <TableCell className="font-mono text-xs">{s.name}</TableCell>
                              <TableCell className="font-mono text-xs text-slate-400">
                                {Object.keys(s.labels).length === 0
                                  ? "—"
                                  : Object.entries(s.labels)
                                      .map(([k, v]) => `${k}=${v}`)
                                      .join(", ")}
                              </TableCell>
                              <TableCell className="text-right font-mono text-xs text-slate-100">
                                {s.value}
                              </TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    )}
                  </CardContent>
                </Card>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
