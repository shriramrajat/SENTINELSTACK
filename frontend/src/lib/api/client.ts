import { z } from "zod";
import {
  AnalyticsResponseSchema,
  CuratedMetricsResponseSchema,
  DashboardSummarySchema,
  GatewaySettingsResponseSchema,
  HealthResponseSchema,
  IncidentsResponseSchema,
  RequestLogsResponseSchema,
  RoutesResponseSchema,
  SystemStatusSchema,
  TokenResponseSchema,
  UpstreamsResponseSchema,
  UserProfileSchema,
} from "./schemas";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

const DEFAULT_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL || "/api/gateway";
const DEFAULT_TIMEOUT_MS = 10_000;

let authToken: string | null = null;
const TOKEN_STORAGE_KEY = "sentinelstack_console_token";

export function getStoredToken(): string | null {
  if (authToken) return authToken;
  if (typeof window !== "undefined") {
    authToken = window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
  }
  return authToken;
}

export function setStoredToken(token: string | null): void {
  authToken = token;
  if (typeof window !== "undefined") {
    if (token) {
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  }
}

async function requestJson<T>(
  path: string,
  schema: z.ZodType<T, z.ZodTypeDef, unknown>,
  init?: RequestInit & { timeoutMs?: number }
): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), init?.timeoutMs ?? DEFAULT_TIMEOUT_MS);

  const headers = new Headers(init?.headers);
  const token = getStoredToken();
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  try {
    const resp = await fetch(`${DEFAULT_BASE_URL}${path}`, {
      ...init,
      headers,
      signal: controller.signal,
    });

    if (!resp.ok) {
      let detail = `Request failed with status ${resp.status}`;
      try {
        const body = (await resp.json()) as { detail?: string };
        if (body?.detail) detail = body.detail;
      } catch {
        // ignore non-JSON error bodies
      }
      throw new ApiError(resp.status, detail);
    }

    const json = (await resp.json()) as unknown;
    return schema.parse(json);
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err instanceof Error && err.name === "AbortError") {
      throw new ApiError(504, "Gateway API request timed out.");
    }
    throw new ApiError(503, err instanceof Error ? err.message : "Network error");
  } finally {
    clearTimeout(timer);
  }
}

export interface LogsQueryParams {
  limit?: number;
  offset?: number;
  minutes?: number;
  method?: string;
  statusClass?: string;
  q?: string;
}

export const gatewayApi = {
  getHealth: () => requestJson("/health", HealthResponseSchema),
  getSystemStatus: () => requestJson("/stats/status", SystemStatusSchema),
  getDashboardSummary: (minutes = 60) =>
    requestJson(`/stats/dashboard?minutes=${minutes}`, DashboardSummarySchema),
  getIncidents: (limit = 10) =>
    requestJson(`/stats/incidents?limit=${limit}`, IncidentsResponseSchema),
  login: async (email: string, password: string) => {
    const body = new URLSearchParams({ username: email, password });
    return requestJson("/auth/login", TokenResponseSchema, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: body.toString(),
    });
  },
  getMe: () => requestJson("/auth/me", UserProfileSchema),
  getRoutes: () => requestJson("/admin/gateway/routes", RoutesResponseSchema),
  getUpstreams: () => requestJson("/admin/gateway/upstreams", UpstreamsResponseSchema),
  getAnalytics: (minutes = 60) =>
    requestJson(`/admin/gateway/analytics?minutes=${minutes}`, AnalyticsResponseSchema),
  getLogs: (params: LogsQueryParams = {}) => {
    const sp = new URLSearchParams();
    if (params.limit !== undefined) sp.set("limit", String(params.limit));
    if (params.offset !== undefined) sp.set("offset", String(params.offset));
    if (params.minutes !== undefined) sp.set("minutes", String(params.minutes));
    if (params.method && params.method !== "ALL") sp.set("method", params.method);
    if (params.statusClass && params.statusClass !== "ALL") sp.set("status_class", params.statusClass);
    if (params.q?.trim()) sp.set("q", params.q.trim());
    return requestJson(`/admin/gateway/logs?${sp.toString()}`, RequestLogsResponseSchema);
  },
  getCuratedMetrics: () =>
    requestJson("/admin/gateway/metrics", CuratedMetricsResponseSchema),
  getSettings: () => requestJson("/admin/gateway/settings", GatewaySettingsResponseSchema),
};
