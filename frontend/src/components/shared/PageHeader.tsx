import { ChevronRight } from "lucide-react";
import { Badge } from "@/components/ui/badge";

interface PageHeaderProps {
  title: string;
  description: string;
  freshness?: "Live" | "Sampled" | "Historical" | "Read-Only";
  actions?: React.ReactNode;
}

export function PageHeader({
  title,
  description,
  freshness = "Live",
  actions,
}: PageHeaderProps) {
  const variant =
    freshness === "Live"
      ? "info"
      : freshness === "Sampled"
        ? "warning"
        : "neutral";

  return (
    <div className="mb-6 flex flex-col justify-between gap-4 border-b border-slate-800/80 pb-4 sm:flex-row sm:items-center">
      <div>
        <div className="flex items-center gap-1.5 text-xs text-slate-400">
          <span>SentinelStack Console</span>
          <ChevronRight className="h-3.5 w-3.5" />
          <span className="text-slate-200">{title}</span>
        </div>
        <div className="mt-1 flex items-center gap-3">
          <h1 className="text-xl font-semibold tracking-tight text-slate-100">{title}</h1>
          <Badge variant={variant}>{freshness}</Badge>
        </div>
        <p className="mt-1 text-xs text-slate-400">{description}</p>
      </div>
      {actions ? <div className="flex items-center gap-2">{actions}</div> : null}
    </div>
  );
}
