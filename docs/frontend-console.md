# SentinelStack Console (Phase 5 Frontend)

## Overview
SentinelStack Console is a Next.js (App Router) + TypeScript strict-mode control and observability dashboard for the SentinelStack API Gateway.

## Tech Stack
- **Framework:** Next.js 15 (App Router), React 19, TypeScript (`strict: true`, `noUncheckedIndexedAccess: true`)
- **Styling & UI:** Tailwind CSS v4, shadcn/ui-aligned primitives, Lucide icons
- **Data & Charts:** TanStack Query v5, Recharts, React Hook Form + Zod
- **Testing:** Vitest + React Testing Library (`jsdom`)

## Architecture
- **BFF Proxy (`frontend/src/app/api/gateway/[...path]/route.ts`):** Forwards browser requests to `GATEWAY_API_URL` (default `http://127.0.0.1:8000`) server-side, avoiding browser CORS issues and keeping backend URLs out of client bundles.
- **Typed API Client (`frontend/src/lib/api/client.ts` & `schemas.ts`):** Centralized timeout (`10s`), Bearer token injection, `ApiError` normalization, and runtime Zod schema validation.
- **Auth (`frontend/src/hooks/use-auth.tsx`):** Authenticates via `POST /auth/login` (OAuth2 form) and `GET /auth/me`. Admin-only endpoints require `role === "admin"`.

## Backend API Contract
### Reused Endpoints
- `GET /health` — Gateway connectivity, environment, request IP
- `POST /auth/login`, `GET /auth/me` — Operator JWT login and profile
- `GET /stats/status`, `GET /stats/dashboard?minutes=60`, `GET /stats/incidents?limit=10`

### New Secured Endpoints (`sentinelstack/admin/gateway_router.py`, `Depends(get_admin_user)`)
- `GET /admin/gateway/routes` — Read-only `RouteRegistry` inspection
- `GET /admin/gateway/upstreams` — Multi-instance pools, health states, per-instance circuit breakers, and cumulative Prometheus LB/retry/failover counters
- `GET /admin/gateway/logs` — Paginated, filtered `RequestLog` records (no tokens, passwords, or auth headers)
- `GET /admin/gateway/analytics` — Request volume, error rate, p50/p95/p99 latency percentiles, and status class distribution from `RequestLog`
- `GET /admin/gateway/metrics` — Curated, bounded-cardinality Prometheus metric families in JSON
- `GET /admin/gateway/settings` — Non-secret runtime configuration with explicit read-only capability flags

## Read-Only & Security Boundaries
- Routes, upstreams, circuit-breaker states, and runtime settings are **read-only** because gateway configuration is operator-controlled via environment variables (`PROXY_UPSTREAMS`, `PROXY_ROUTES`, etc.). No unauthenticated or fake mutation endpoints are exposed.
- `SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `OPENAI_API_KEY`, and raw Prometheus admin endpoints are never exposed to the browser.

## Environment Variables (`frontend/.env.example`)
- `GATEWAY_API_URL=http://127.0.0.1:8000` (server-side BFF target)
- `NEXT_PUBLIC_API_BASE_URL=/api/gateway` (optional override)

## Local Development & Verification
```bash
# Terminal 1: Start FastAPI gateway
uvicorn sentinelstack.gateway.main:app --host 127.0.0.1 --port 8000

# Terminal 2: Start Next.js Console
cd frontend
npm install
npm run dev

# Verification checks
npm run typecheck
npm run lint
npm test
npm run build
```
