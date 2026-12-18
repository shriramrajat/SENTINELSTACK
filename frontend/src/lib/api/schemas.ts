import { z } from "zod";

export const HealthResponseSchema = z.object({
  status: z.string(),
  env: z.string(),
  request_id: z.string(),
  your_ip: z.string(),
});
export type HealthResponse = z.infer<typeof HealthResponseSchema>;

export const TokenResponseSchema = z.object({
  access_token: z.string(),
  token_type: z.string(),
});
export type TokenResponse = z.infer<typeof TokenResponseSchema>;

export const UserProfileSchema = z.object({
  id: z.string(),
  email: z.string(),
  role: z.string(),
  tier: z.string().optional().default("free"),
  is_active: z.boolean().optional().default(true),
});
export type UserProfile = z.infer<typeof UserProfileSchema>;

export const DashboardSummarySchema = z.object({
  window_minutes: z.number(),
  total_requests: z.number(),
  error_rate_percent: z.number(),
  avg_latency_ms: z.number(),
  rpm: z.number(),
});
export type DashboardSummary = z.infer<typeof DashboardSummarySchema>;

export const SystemStatusSchema = z.object({
  status: z.string(),
  active_incident: z.boolean().optional(),
  ai_available: z.boolean().optional(),
  message: z.string().optional(),
  incident: z
    .object({
      id: z.string().optional(),
      severity: z.string().optional(),
      description: z.string().optional(),
      ai_summary: z.string().nullable().optional(),
      ai_action_items: z.array(z.string()).nullable().optional(),
    })
    .nullable()
    .optional(),
});
export type SystemStatus = z.infer<typeof SystemStatusSchema>;

export const IncidentItemSchema = z.object({
  id: z.union([z.string(), z.number()]),
  status: z.string(),
  severity: z.string(),
  description: z.string(),
  affected_endpoints: z.unknown().nullable().optional(),
  start_time: z.string().nullable(),
  end_time: z.string().nullable(),
  ai_summary: z.string().nullable().optional(),
  ai_action_items: z.unknown().nullable().optional(),
});
export const IncidentsResponseSchema = z.object({
  incidents: z.array(IncidentItemSchema),
});
export type IncidentsResponse = z.infer<typeof IncidentsResponseSchema>;

export const RouteConfigSchema = z.object({
  id: z.string(),
  path_prefix: z.string(),
  methods: z.array(z.string()),
  upstream_id: z.string(),
  rewrite_prefix: z.string().nullable(),
  timeout_seconds: z.number().nullable(),
  enabled: z.boolean(),
  require_auth: z.boolean(),
  max_retries: z.number(),
  retry_methods: z.array(z.string()),
  retry_on_timeout: z.boolean(),
});
export const RoutesResponseSchema = z.object({
  routes: z.array(RouteConfigSchema),
  total: z.number(),
  mode: z.string(),
});
export type GatewayRoute = z.infer<typeof RouteConfigSchema>;
export type RoutesResponse = z.infer<typeof RoutesResponseSchema>;

export const UpstreamInstanceSchema = z.object({
  id: z.string(),
  base_url: z.string(),
  weight: z.number(),
  enabled: z.boolean(),
  healthy: z.boolean(),
  consecutive_health_failures: z.number(),
  consecutive_health_successes: z.number(),
  last_error: z.string().nullable(),
  circuit_breaker: z.object({
    state: z.enum(["CLOSED", "OPEN", "HALF_OPEN"]),
    consecutive_failures: z.number(),
    transitions: z.object({
      open: z.number(),
      half_open: z.number(),
      closed: z.number(),
    }),
  }),
  metrics: z.object({
    lb_selections: z.number(),
    requests_executed: z.number(),
    health_checks_healthy: z.number(),
    health_checks_unhealthy: z.number(),
  }),
});

export const UpstreamPoolSchema = z.object({
  id: z.string(),
  load_balancing: z.string(),
  timeout_seconds: z.number().nullable(),
  preserve_host: z.boolean(),
  forward_auth_headers: z.boolean(),
  health_check: z
    .object({
      enabled: z.boolean(),
      path: z.string(),
      interval_seconds: z.number(),
      timeout_seconds: z.number(),
      unhealthy_threshold: z.number(),
      healthy_threshold: z.number(),
    })
    .nullable(),
  circuit_breaker_config: z.object({
    failure_threshold: z.number(),
    recovery_timeout_seconds: z.number(),
    half_open_max_probes: z.number(),
  }),
  metrics: z.object({
    retries_total: z.number(),
    failovers_total: z.number(),
    no_healthy_upstream_total: z.number(),
  }),
  instances: z.array(UpstreamInstanceSchema),
});

export const UpstreamsResponseSchema = z.object({
  summary: z.object({
    total_upstreams: z.number(),
    total_instances: z.number(),
    healthy_instances: z.number(),
    unhealthy_instances: z.number(),
    open_circuit_breakers: z.number(),
    half_open_circuit_breakers: z.number(),
  }),
  upstreams: z.array(UpstreamPoolSchema),
  mode: z.string(),
});
export type UpstreamInstance = z.infer<typeof UpstreamInstanceSchema>;
export type UpstreamPool = z.infer<typeof UpstreamPoolSchema>;
export type UpstreamsResponse = z.infer<typeof UpstreamsResponseSchema>;

export const RequestLogItemSchema = z.object({
  id: z.union([z.string(), z.number()]),
  request_id: z.string(),
  timestamp: z.string().nullable(),
  method: z.string(),
  path: z.string(),
  status_code: z.number(),
  latency_ms: z.number(),
  error_flag: z.boolean(),
  client_ip: z.string().nullable(),
  user_id: z.string().nullable(),
});
export const RequestLogsResponseSchema = z.object({
  items: z.array(RequestLogItemSchema),
  total: z.number(),
  limit: z.number(),
  offset: z.number(),
});
export type RequestLogItem = z.infer<typeof RequestLogItemSchema>;
export type RequestLogsResponse = z.infer<typeof RequestLogsResponseSchema>;

export const AnalyticsResponseSchema = z.object({
  window_minutes: z.number(),
  data_source: z.string(),
  summary: z.object({
    total_requests: z.number(),
    error_count: z.number(),
    error_rate_percent: z.number(),
    rpm: z.number(),
    rps: z.number(),
    avg_latency_ms: z.number(),
    p50_latency_ms: z.number(),
    p95_latency_ms: z.number(),
    p99_latency_ms: z.number(),
  }),
  status_distribution: z.object({
    "2xx": z.number(),
    "3xx": z.number(),
    "4xx": z.number(),
    "5xx": z.number(),
  }),
  timeseries: z.array(
    z.object({
      time: z.string(),
      requests: z.number(),
      errors: z.number(),
      avg_latency_ms: z.number(),
    })
  ),
});
export type AnalyticsResponse = z.infer<typeof AnalyticsResponseSchema>;

export const CuratedMetricsResponseSchema = z.object({
  metrics: z.array(
    z.object({
      name: z.string(),
      type: z.string(),
      documentation: z.string(),
      samples: z.array(
        z.object({
          name: z.string(),
          labels: z.record(z.string()),
          value: z.number(),
        })
      ),
    })
  ),
  total_families: z.number(),
});
export type CuratedMetricsResponse = z.infer<typeof CuratedMetricsResponseSchema>;

export const GatewaySettingsResponseSchema = z.object({
  runtime: z.object({
    app_name: z.string(),
    env: z.string(),
    algorithm: z.string(),
    access_token_expire_minutes: z.number(),
    rate_limit_failure_mode: z.string(),
    redis_circuit_breaker_seconds: z.number(),
    trust_fly_client_ip: z.boolean(),
    trusted_proxies_count: z.number(),
    proxy_connect_timeout_seconds: z.number(),
    proxy_read_timeout_seconds: z.number(),
    proxy_write_timeout_seconds: z.number(),
    proxy_pool_timeout_seconds: z.number(),
    proxy_max_connections: z.number(),
    proxy_max_keepalive_connections: z.number(),
    proxy_keepalive_expiry_seconds: z.number(),
    incident_threshold_latency_ms: z.number(),
    incident_threshold_error_rate: z.number(),
    ai_configured: z.boolean(),
  }),
  capabilities: z.object({
    routes_editable: z.boolean(),
    upstreams_editable: z.boolean(),
    circuit_breaker_override: z.boolean(),
    runtime_settings_editable: z.boolean(),
    reason: z.string(),
  }),
});
export type GatewaySettingsResponse = z.infer<typeof GatewaySettingsResponseSchema>;
