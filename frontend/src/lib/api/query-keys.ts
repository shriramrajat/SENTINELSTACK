import type { LogsQueryParams } from "./client";

export const gatewayKeys = {
  all: ["gateway"] as const,
  health: () => [...gatewayKeys.all, "health"] as const,
  status: () => [...gatewayKeys.all, "status"] as const,
  summary: (minutes: number) => [...gatewayKeys.all, "summary", minutes] as const,
  incidents: (limit: number) => [...gatewayKeys.all, "incidents", limit] as const,
  me: () => [...gatewayKeys.all, "me"] as const,
  routes: () => [...gatewayKeys.all, "routes"] as const,
  upstreams: () => [...gatewayKeys.all, "upstreams"] as const,
  analytics: (minutes: number) => [...gatewayKeys.all, "analytics", minutes] as const,
  logs: (params: LogsQueryParams) => [...gatewayKeys.all, "logs", params] as const,
  metrics: () => [...gatewayKeys.all, "metrics"] as const,
  settings: () => [...gatewayKeys.all, "settings"] as const,
};
