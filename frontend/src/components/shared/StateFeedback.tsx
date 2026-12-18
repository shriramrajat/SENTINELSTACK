"use client";

import { AlertTriangle, Inbox, Lock, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { useAuth } from "@/hooks/use-auth";

export function LoadingGrid({ cards = 4 }: { cards?: number }) {
  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      {Array.from({ length: cards }).map((_, idx) => (
        <Card key={idx}>
          <CardContent className="space-y-3 p-4">
            <Skeleton className="h-3 w-24" />
            <Skeleton className="h-7 w-20" />
            <Skeleton className="h-3 w-32" />
          </CardContent>
        </Card>
      ))}
    </div>
  );
}

export function ErrorBanner({
  title = "Failed to load telemetry",
  message,
  onRetry,
}: {
  title?: string;
  message: string;
  onRetry?: () => void;
}) {
  return (
    <Card className="border-red-500/30 bg-red-950/20">
      <CardContent className="flex flex-col items-start justify-between gap-3 p-4 sm:flex-row sm:items-center">
        <div className="flex items-start gap-3">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-red-400" />
          <div>
            <p className="text-sm font-medium text-red-200">{title}</p>
            <p className="text-xs text-red-300/80">{message}</p>
          </div>
        </div>
        {onRetry ? (
          <Button variant="outline" size="sm" onClick={onRetry}>
            <RefreshCw className="h-3.5 w-3.5" />
            Retry
          </Button>
        ) : null}
      </CardContent>
    </Card>
  );
}

export function EmptyState({
  title,
  description,
}: {
  title: string;
  description: string;
}) {
  return (
    <Card className="border-dashed border-slate-800 bg-slate-950/40">
      <CardContent className="flex flex-col items-center justify-center py-12 text-center">
        <Inbox className="h-8 w-8 text-slate-500" />
        <p className="mt-3 text-sm font-medium text-slate-200">{title}</p>
        <p className="mt-1 max-w-md text-xs text-slate-400">{description}</p>
      </CardContent>
    </Card>
  );
}

export function AdminAuthRequired({ resource }: { resource: string }) {
  const { isAuthenticated, setLoginModalOpen } = useAuth();
  return (
    <Card className="border-slate-800 bg-[#0d131f]">
      <CardContent className="flex flex-col items-center justify-center py-12 text-center">
        <Lock className="h-8 w-8 text-sky-400" />
        <h2 className="mt-3 text-base font-semibold text-slate-100">
          {isAuthenticated ? "Administrator Privileges Required" : "Admin Sign-In Required"}
        </h2>
        <p className="mt-1 max-w-md text-xs text-slate-400">
          {isAuthenticated
            ? `Your current account does not have the 'admin' role required to inspect ${resource}.`
            : `Sign in with a SentinelStack administrator account to inspect ${resource}.`}
        </p>
        {!isAuthenticated ? (
          <Button className="mt-4" size="sm" onClick={() => setLoginModalOpen(true)}>
            Sign In as Admin
          </Button>
        ) : null}
      </CardContent>
    </Card>
  );
}
