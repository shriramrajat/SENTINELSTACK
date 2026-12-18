"use client";

import React, { useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  BarChart3,
  FileText,
  Gauge,
  GitBranch,
  LayoutDashboard,
  LogIn,
  LogOut,
  Menu,
  PanelLeftClose,
  PanelLeftOpen,
  Scale,
  Server,
  Settings,
  ShieldAlert,
  ShieldCheck,
  User as UserIcon,
  X,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { LoginDialog } from "@/components/shared/LoginDialog";
import { useAuth } from "@/hooks/use-auth";
import { useGatewayHealth } from "@/hooks/use-gateway-queries";
import { cn } from "@/lib/utils";

export const NAV_ITEMS = [
  { href: "/", label: "Overview", icon: LayoutDashboard },
  { href: "/routes", label: "Routes", icon: GitBranch },
  { href: "/upstreams", label: "Upstreams", icon: Server },
  { href: "/load-balancing", label: "Load Balancing", icon: Scale },
  { href: "/circuit-breakers", label: "Circuit Breakers", icon: ShieldAlert },
  { href: "/analytics", label: "Traffic Analytics", icon: BarChart3 },
  { href: "/logs", label: "Request Logs", icon: FileText },
  { href: "/metrics", label: "Metrics", icon: Gauge },
  { href: "/settings", label: "Settings", icon: Settings },
] as const;

export function ConsoleShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const { user, isAuthenticated, logout, setLoginModalOpen } = useAuth();
  const healthQuery = useGatewayHealth();

  const gatewayConnected = healthQuery.isSuccess && healthQuery.data.status === "active";
  const envName = healthQuery.data?.env ?? "unknown";

  const renderNavLinks = (isMobile = false) => (
    <nav aria-label="Primary navigation" className="flex-1 space-y-1 px-2 py-3">
      {NAV_ITEMS.map((item) => {
        const Icon = item.icon;
        const active = item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
        return (
          <Link
            key={item.href}
            href={item.href}
            onClick={() => {
              if (isMobile) setMobileOpen(false);
            }}
            className={cn(
              "flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400",
              active
                ? "bg-sky-500/15 text-sky-300"
                : "text-slate-400 hover:bg-slate-800/70 hover:text-slate-100"
            )}
            title={collapsed && !isMobile ? item.label : undefined}
          >
            <Icon className="h-4 w-4 shrink-0" />
            {!collapsed || isMobile ? <span>{item.label}</span> : null}
          </Link>
        );
      })}
    </nav>
  );

  return (
    <div className="flex min-h-screen bg-[#070b12] text-slate-100">
      {/* Desktop Sidebar */}
      <aside
        className={cn(
          "hidden border-r border-slate-800/90 bg-[#0a0f1a] transition-all duration-200 md:flex md:flex-col",
          collapsed ? "md:w-16" : "md:w-60"
        )}
      >
        <div className="flex h-14 items-center justify-between border-b border-slate-800/90 px-3">
          <Link href="/" className="flex items-center gap-2.5 overflow-hidden">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-sky-500/15 text-sky-400">
              <ShieldCheck className="h-5 w-5" />
            </div>
            {!collapsed ? (
              <div className="leading-tight">
                <span className="block text-sm font-semibold tracking-tight text-slate-100">
                  SentinelStack
                </span>
                <span className="block text-[10px] uppercase tracking-wider text-slate-400">
                  Control Console
                </span>
              </div>
            ) : null}
          </Link>
          <button
            type="button"
            onClick={() => setCollapsed((c) => !c)}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            {collapsed ? (
              <PanelLeftOpen className="h-4 w-4" />
            ) : (
              <PanelLeftClose className="h-4 w-4" />
            )}
          </button>
        </div>

        {renderNavLinks(false)}

        <div className="border-t border-slate-800/90 p-3 text-xs text-slate-400">
          {!collapsed ? (
            <div className="flex items-center justify-between">
              <span>API Gateway</span>
              <span className="font-mono text-[11px] text-slate-300">v2.0</span>
            </div>
          ) : (
            <Activity className="mx-auto h-4 w-4 text-slate-500" />
          )}
        </div>
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen ? (
        <div className="fixed inset-0 z-40 flex md:hidden" role="dialog" aria-modal="true">
          <div
            className="fixed inset-0 bg-black/70"
            onClick={() => setMobileOpen(false)}
          />
          <aside className="relative z-50 flex w-64 flex-col border-r border-slate-800 bg-[#0a0f1a]">
            <div className="flex h-14 items-center justify-between border-b border-slate-800 px-4">
              <div className="flex items-center gap-2">
                <ShieldCheck className="h-5 w-5 text-sky-400" />
                <span className="text-sm font-semibold text-slate-100">SentinelStack</span>
              </div>
              <button
                type="button"
                aria-label="Close navigation menu"
                onClick={() => setMobileOpen(false)}
                className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            {renderNavLinks(true)}
          </aside>
        </div>
      ) : null}

      {/* Main Content Area */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center justify-between border-b border-slate-800/90 bg-[#0a0f1a]/95 px-4 backdrop-blur">
          <div className="flex items-center gap-3">
            <button
              type="button"
              aria-label="Open navigation menu"
              onClick={() => setMobileOpen(true)}
              className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-slate-100 md:hidden"
            >
              <Menu className="h-5 w-5" />
            </button>

            <Badge variant={gatewayConnected ? "success" : "danger"}>
              <span
                className={cn(
                  "h-1.5 w-1.5 rounded-full",
                  gatewayConnected ? "bg-emerald-400" : "bg-red-400"
                )}
              />
              {gatewayConnected ? "Gateway Connected" : "Gateway Unreachable"}
            </Badge>

            <Badge variant="info" className="hidden sm:inline-flex">
              env: {envName}
            </Badge>
          </div>

          <div className="flex items-center gap-3">
            {isAuthenticated && user ? (
              <div className="flex items-center gap-2">
                <div className="hidden items-center gap-2 rounded-md border border-slate-800 bg-slate-900/70 px-2.5 py-1 text-xs sm:flex">
                  <UserIcon className="h-3.5 w-3.5 text-sky-400" />
                  <span className="max-w-[160px] truncate text-slate-200">{user.email}</span>
                  <Badge variant="neutral">{user.role}</Badge>
                </div>
                <Button variant="outline" size="sm" onClick={logout}>
                  <LogOut className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">Sign Out</span>
                </Button>
              </div>
            ) : (
              <Button size="sm" onClick={() => setLoginModalOpen(true)}>
                <LogIn className="h-3.5 w-3.5" />
                Sign In
              </Button>
            )}
          </div>
        </header>

        <main className="flex-1 p-4 sm:p-6">{children}</main>
      </div>

      <LoginDialog />
    </div>
  );
}
