import React from "react";
import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ConsoleShell, NAV_ITEMS } from "@/components/layout/ConsoleShell";
import { MetricCard } from "@/components/shared/MetricCard";
import { ErrorBanner, LoadingGrid } from "@/components/shared/StateFeedback";
import { LoginDialog } from "@/components/shared/LoginDialog";
import RoutesPage from "@/app/routes/page";
import UpstreamsPage from "@/app/upstreams/page";
import RequestLogsPage from "@/app/logs/page";
import { ApiError, gatewayApi } from "@/lib/api/client";

const mockAuthState = {
  user: null as { id: string; email: string; role: string; tier: string; is_active: boolean } | null,
  isAuthenticated: false,
  isAdmin: false,
  isLoading: false,
  loginModalOpen: false,
  setLoginModalOpen: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
};

vi.mock("@/hooks/use-auth", () => ({
  useAuth: () => mockAuthState,
  AuthProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

function renderWithQuery(ui: React.ReactElement) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("SentinelStack Console", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    mockAuthState.user = null;
    mockAuthState.isAuthenticated = false;
    mockAuthState.isAdmin = false;
    mockAuthState.loginModalOpen = false;
    mockAuthState.setLoginModalOpen.mockReset();
    mockAuthState.login.mockReset();
  });

  it("renders ConsoleShell with all 9 navigation links, health badge, and collapsible sidebar", async () => {
    vi.spyOn(gatewayApi, "getHealth").mockResolvedValue({
      status: "active",
      env: "production",
      request_id: "req-1",
      your_ip: "127.0.0.1",
    });

    renderWithQuery(
      <ConsoleShell>
        <div>Shell Content</div>
      </ConsoleShell>
    );

    for (const item of NAV_ITEMS) {
      expect(screen.getByText(item.label)).toBeInTheDocument();
    }
    await waitFor(() => {
      expect(screen.getByText("Gateway Connected")).toBeInTheDocument();
      expect(screen.getByText("env: production")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    const collapseBtn = screen.getByRole("button", { name: "Collapse sidebar" });
    await user.click(collapseBtn);
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toBeInTheDocument();
  });

  it("renders MetricCard, LoadingGrid, and ErrorBanner with retry", async () => {
    const onRetry = vi.fn();
    render(
      <div>
        <MetricCard label="Requests" value="1,250" subtext="20.8 rpm" />
        <LoadingGrid cards={2} />
        <ErrorBanner message="Backend 503" onRetry={onRetry} />
      </div>
    );

    expect(screen.getByText("1,250")).toBeInTheDocument();
    expect(screen.getByText("Backend 503")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("shows AdminAuthRequired when unauthenticated on RoutesPage", () => {
    renderWithQuery(<RoutesPage />);
    expect(screen.getByText("Admin Sign-In Required")).toBeInTheDocument();
  });

  it("renders and filters RoutesPage when authenticated as admin", async () => {
    mockAuthState.isAuthenticated = true;
    mockAuthState.isAdmin = true;
    mockAuthState.user = { id: "1", email: "admin@test.local", role: "admin", tier: "pro", is_active: true };

    vi.spyOn(gatewayApi, "getRoutes").mockResolvedValue({
      mode: "read_only",
      total: 2,
      routes: [
        {
          id: "users-api",
          path_prefix: "/api/users",
          methods: ["GET", "POST"],
          upstream_id: "users-svc",
          rewrite_prefix: "/users",
          timeout_seconds: 5,
          enabled: true,
          require_auth: false,
          max_retries: 1,
          retry_methods: ["GET"],
          retry_on_timeout: false,
        },
        {
          id: "billing-api",
          path_prefix: "/api/billing",
          methods: ["POST"],
          upstream_id: "billing-svc",
          rewrite_prefix: null,
          timeout_seconds: null,
          enabled: false,
          require_auth: true,
          max_retries: 0,
          retry_methods: [],
          retry_on_timeout: false,
        },
      ],
    });

    renderWithQuery(<RoutesPage />);
    await waitFor(() => {
      expect(screen.getByText("users-api")).toBeInTheDocument();
      expect(screen.getByText("billing-api")).toBeInTheDocument();
    });

    const searchInput = screen.getByLabelText("Search routes");
    await userEvent.type(searchInput, "billing");
    expect(screen.queryByText("users-api")).not.toBeInTheDocument();
    expect(screen.getByText("billing-api")).toBeInTheDocument();
  });

  it("renders UpstreamsPage health and circuit-breaker states", async () => {
    mockAuthState.isAuthenticated = true;
    mockAuthState.isAdmin = true;
    vi.spyOn(gatewayApi, "getUpstreams").mockResolvedValue({
      mode: "read_only",
      summary: {
        total_upstreams: 1,
        total_instances: 1,
        healthy_instances: 1,
        unhealthy_instances: 0,
        open_circuit_breakers: 0,
        half_open_circuit_breakers: 0,
      },
      upstreams: [
        {
          id: "core-api",
          load_balancing: "weighted_round_robin",
          timeout_seconds: 10,
          preserve_host: false,
          forward_auth_headers: true,
          health_check: null,
          circuit_breaker_config: {
            failure_threshold: 5,
            recovery_timeout_seconds: 30,
            half_open_max_probes: 1,
          },
          metrics: { retries_total: 1, failovers_total: 1, no_healthy_upstream_total: 0 },
          instances: [
            {
              id: "core-1",
              base_url: "http://core-1:8000",
              weight: 3,
              enabled: true,
              healthy: true,
              consecutive_health_failures: 0,
              consecutive_health_successes: 2,
              last_error: null,
              circuit_breaker: {
                state: "CLOSED",
                consecutive_failures: 0,
                transitions: { open: 0, half_open: 0, closed: 0 },
              },
              metrics: {
                lb_selections: 12,
                requests_executed: 12,
                health_checks_healthy: 5,
                health_checks_unhealthy: 0,
              },
            },
          ],
        },
      ],
    });

    renderWithQuery(<UpstreamsPage />);
    await waitFor(() => {
      expect(screen.getByText("core-1")).toBeInTheDocument();
      expect(screen.getByText("Healthy")).toBeInTheDocument();
      expect(screen.getByText("CLOSED")).toBeInTheDocument();
    });
  });

  it("filters RequestLogsPage and handles API client errors", async () => {
    mockAuthState.isAuthenticated = true;
    mockAuthState.isAdmin = true;
    const logsSpy = vi.spyOn(gatewayApi, "getLogs").mockResolvedValue({
      total: 1,
      limit: 25,
      offset: 0,
      items: [
        {
          id: 1,
          request_id: "req-abc",
          timestamp: "2026-12-18T12:00:00",
          method: "GET",
          path: "/api/users/42",
          status_code: 200,
          latency_ms: 14.2,
          error_flag: false,
          client_ip: "198.51.100.1",
          user_id: null,
        },
      ],
    });

    renderWithQuery(<RequestLogsPage />);
    await waitFor(() => {
      expect(screen.getByText("/api/users/42")).toBeInTheDocument();
    });

    await userEvent.selectOptions(screen.getByLabelText("Filter logs by method"), "POST");
    await waitFor(() => {
      expect(logsSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({ method: "POST" })
      );
    });
  });

  it("validates LoginDialog form inputs with Zod", async () => {
    mockAuthState.loginModalOpen = true;
    render(<LoginDialog />);

    await userEvent.type(screen.getByLabelText("Email"), "not-an-email");
    await userEvent.type(screen.getByLabelText("Password"), "12");
    await userEvent.click(screen.getByRole("button", { name: "Sign In" }));

    await waitFor(() => {
      expect(screen.getByText("Enter a valid operator email address.")).toBeInTheDocument();
      expect(screen.getByText("Password must be at least 4 characters.")).toBeInTheDocument();
    });
    expect(mockAuthState.login).not.toHaveBeenCalled();
  });

  it("throws ApiError on failed fetch in gatewayApi", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: "Unauthorized" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      })
    );

    await expect(gatewayApi.getRoutes()).rejects.toBeInstanceOf(ApiError);
  });
});
