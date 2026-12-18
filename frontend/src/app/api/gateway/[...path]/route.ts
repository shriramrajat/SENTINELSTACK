import { NextRequest, NextResponse } from "next/server";

const UPSTREAM_BASE = process.env.GATEWAY_API_URL || "http://127.0.0.1:8000";

const ALLOWED_EXACT = new Set(["health"]);
const ALLOWED_PREFIXES = ["auth/", "stats/", "ai/", "admin/"];

function isAllowedTargetPath(segments: string[]): boolean {
  if (segments.length === 0) return false;
  if (segments.some((s) => !s || s === "." || s === ".." || s.includes("\\"))) {
    return false;
  }
  const joined = segments.join("/");
  return (
    ALLOWED_EXACT.has(joined) ||
    ALLOWED_PREFIXES.some((prefix) => joined.startsWith(prefix))
  );
}

async function proxyRequest(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
): Promise<NextResponse> {
  const { path } = await context.params;
  if (!isAllowedTargetPath(path)) {
    return NextResponse.json(
      { detail: "Path not permitted via console BFF." },
      { status: 403 }
    );
  }
  const targetPath = path.join("/");
  const search = request.nextUrl.search || "";
  const targetUrl = `${UPSTREAM_BASE}/${targetPath}${search}`;

  const headers = new Headers();
  const auth = request.headers.get("authorization");
  if (auth) headers.set("authorization", auth);
  const contentType = request.headers.get("content-type");
  if (contentType) headers.set("content-type", contentType);

  const controller = new AbortController();
  const timeoutMs = Number(process.env.GATEWAY_TIMEOUT_MS || "45000");
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const body =
      request.method === "GET" || request.method === "HEAD"
        ? undefined
        : await request.arrayBuffer();

    const upstreamResp = await fetch(targetUrl, {
      method: request.method,
      headers,
      body,
      signal: controller.signal,
      cache: "no-store",
    });

    const respHeaders = new Headers();
    const respType = upstreamResp.headers.get("content-type");
    if (respType) respHeaders.set("content-type", respType);

    const payload = await upstreamResp.arrayBuffer();
    return new NextResponse(payload, {
      status: upstreamResp.status,
      headers: respHeaders,
    });
  } catch (err) {
    const isTimeout = err instanceof Error && err.name === "AbortError";
    return NextResponse.json(
      { detail: isTimeout ? "Gateway upstream timed out." : "Gateway backend unreachable." },
      { status: isTimeout ? 504 : 502 }
    );
  } finally {
    clearTimeout(timer);
  }
}

export const GET = proxyRequest;
export const POST = proxyRequest;
export const PATCH = proxyRequest;
export const DELETE = proxyRequest;
