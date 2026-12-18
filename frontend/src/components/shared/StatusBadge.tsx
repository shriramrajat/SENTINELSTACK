import { Badge } from "@/components/ui/badge";

export function StatusBadge({ status }: { status: string }) {
  const norm = status.toUpperCase();
  if (
    norm === "ACTIVE" ||
    norm === "HEALTHY" ||
    norm === "CLOSED" ||
    norm === "ENABLED" ||
    norm === "LIVE"
  ) {
    return (
      <Badge variant="success">
        <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
        {status}
      </Badge>
    );
  }
  if (norm === "HALF_OPEN" || norm === "DEGRADED" || norm === "SAMPLED" || norm === "WARN") {
    return (
      <Badge variant="warning">
        <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
        {status}
      </Badge>
    );
  }
  if (norm === "OPEN" || norm === "UNHEALTHY" || norm === "CRITICAL" || norm === "ERROR") {
    return (
      <Badge variant="danger">
        <span className="h-1.5 w-1.5 rounded-full bg-red-400" />
        {status}
      </Badge>
    );
  }
  return <Badge variant="neutral">{status}</Badge>;
}
