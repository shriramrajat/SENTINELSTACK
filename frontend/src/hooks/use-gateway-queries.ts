"use client";

import { useQuery } from "@tanstack/react-query";
import { gatewayApi, type LogsQueryParams } from "@/lib/api/client";
import { gatewayKeys } from "@/lib/api/query-keys";
import { useAuth } from "./use-auth";

const DEFAULT_POLL_MS = 15_000;

export function useGatewayHealth(refetchIntervalMs = DEFAULT_POLL_MS) {
  return useQuery({
    queryKey: gatewayKeys.health(),
    queryFn: gatewayApi.getHealth,
    refetchInterval: refetchIntervalMs,
    refetchIntervalInBackground: false,
    staleTime: 5_000,
  });
}

export function useSystemStatus(refetchIntervalMs = DEFAULT_POLL_MS) {
  return useQuery({
    queryKey: gatewayKeys.status(),
    queryFn: gatewayApi.getSystemStatus,
    refetchInterval: refetchIntervalMs,
    refetchIntervalInBackground: false,
    staleTime: 5_000,
  });
}

export function useDashboardSummary(minutes = 60, refetchIntervalMs = DEFAULT_POLL_MS) {
  return useQuery({
    queryKey: gatewayKeys.summary(minutes),
    queryFn: () => gatewayApi.getDashboardSummary(minutes),
    refetchInterval: refetchIntervalMs,
    refetchIntervalInBackground: false,
    staleTime: 10_000,
  });
}

export function useIncidents(limit = 10) {
  return useQuery({
    queryKey: gatewayKeys.incidents(limit),
    queryFn: () => gatewayApi.getIncidents(limit),
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    staleTime: 15_000,
  });
}

export function useGatewayRoutes() {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: gatewayKeys.routes(),
    queryFn: gatewayApi.getRoutes,
    enabled: isAdmin,
    staleTime: 30_000,
  });
}

export function useGatewayUpstreams(refetchIntervalMs = 10_000) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: gatewayKeys.upstreams(),
    queryFn: gatewayApi.getUpstreams,
    enabled: isAdmin,
    refetchInterval: refetchIntervalMs,
    refetchIntervalInBackground: false,
    staleTime: 5_000,
  });
}

export function useTrafficAnalytics(minutes = 60) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: gatewayKeys.analytics(minutes),
    queryFn: () => gatewayApi.getAnalytics(minutes),
    enabled: isAdmin,
    refetchInterval: 20_000,
    refetchIntervalInBackground: false,
    staleTime: 10_000,
  });
}

export function useRequestLogs(params: LogsQueryParams) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: gatewayKeys.logs(params),
    queryFn: () => gatewayApi.getLogs(params),
    enabled: isAdmin,
    staleTime: 5_000,
  });
}

export function useCuratedMetrics(refetchIntervalMs = 15_000) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: gatewayKeys.metrics(),
    queryFn: gatewayApi.getCuratedMetrics,
    enabled: isAdmin,
    refetchInterval: refetchIntervalMs,
    refetchIntervalInBackground: false,
    staleTime: 5_000,
  });
}

export function useGatewaySettings() {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: gatewayKeys.settings(),
    queryFn: gatewayApi.getSettings,
    enabled: isAdmin,
    staleTime: 60_000,
  });
}
