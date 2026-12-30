/**
 * Same-origin reverse proxy to the FastAPI backend.
 *
 * Implemented as a Route Handler (not a next.config rewrite) so that FORGE_API_URL is read at
 * request time; this lets one built image target any backend (local, Docker Compose, cloud).
 * Only a fixed allowlist of headers is forwarded in each direction.
 */
const FORWARD_REQUEST = ["authorization", "content-type", "accept", "x-request-id", "x-correlation-id", "cookie", "idempotency-key"];
const FORWARD_RESPONSE = ["content-type", "content-disposition", "x-total-count", "x-request-id", "x-correlation-id", "set-cookie", "retry-after", "cache-control"];

function backend() {
  return (process.env.FORGE_API_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");
}

async function proxy(request: Request, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  if (path.some((p) => p === ".." || p.includes("\\"))) return Response.json({ detail: "Invalid path" }, { status: 400 });
  const incoming = new URL(request.url);
  const target = `${backend()}/api/${path.map(encodeURIComponent).join("/")}${incoming.search}`;

  const headers = new Headers();
  for (const name of FORWARD_REQUEST) {
    const v = request.headers.get(name);
    if (v) headers.set(name, v);
  }
  const forwardedFor = request.headers.get("x-forwarded-for");
  if (forwardedFor) headers.set("x-forwarded-for", forwardedFor);

  const hasBody = !["GET", "HEAD"].includes(request.method);
  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: request.method,
      headers,
      body: hasBody ? await request.arrayBuffer() : undefined,
      redirect: "manual",
      cache: "no-store",
      signal: AbortSignal.timeout(60_000),
    });
  } catch {
    return Response.json({ detail: "Backend unavailable" }, { status: 502 });
  }
  const out = new Headers();
  for (const name of FORWARD_RESPONSE) {
    if (name === "set-cookie") upstream.headers.getSetCookie().forEach((c) => out.append("set-cookie", c));
    else {
      const v = upstream.headers.get(name);
      if (v) out.set(name, v);
    }
  }
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const PATCH = proxy;
export const DELETE = proxy;
