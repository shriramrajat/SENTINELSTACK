import React from "react";
import { Card, CardContent } from "@/components/ui/card";
import { cn } from "@/lib/utils";

interface MetricCardProps {
  label: string;
  value: string | number;
  subtext?: string;
  icon?: React.ReactNode;
  tone?: "default" | "success" | "warning" | "danger";
}

export function MetricCard({
  label,
  value,
  subtext,
  icon,
  tone = "default",
}: MetricCardProps) {
  const valueColor =
    tone === "success"
      ? "text-emerald-400"
      : tone === "warning"
        ? "text-amber-400"
        : tone === "danger"
          ? "text-red-400"
          : "text-slate-100";

  return (
    <Card className="border-slate-800/90 bg-[#0d131f]">
      <CardContent className="p-4">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
            {label}
          </span>
          {icon ? <span className="text-slate-400">{icon}</span> : null}
        </div>
        <div className={cn("mt-2 text-2xl font-semibold tabular-nums", valueColor)}>
          {value}
        </div>
        {subtext ? <p className="mt-1 text-xs text-slate-400">{subtext}</p> : null}
      </CardContent>
    </Card>
  );
}
