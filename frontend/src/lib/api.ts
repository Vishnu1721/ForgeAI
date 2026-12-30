/**
 * Typed client for the ForgeAI FastAPI backend.
 *
 * All requests go to same-origin `/api/*`; Next.js rewrites proxy them to the
 * backend (see next.config.ts), so no CORS relaxation is required.
 */
import { getAccessToken, onUnauthorized } from "./session";

export class ApiError extends Error {
  status: number;
  detail: unknown;
  /** Correlation id of the failed request: shown to users and searchable in the server logs and traces. */
  requestId?: string;
  constructor(status: number, detail: unknown, requestId?: string) {
    super(typeof detail === "string" ? detail : detailMessage(detail) || `Request failed (${status})`);
    this.status = status;
    this.detail = detail;
    this.requestId = requestId;
  }
}

function newRequestId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID().replaceAll("-", "") : `${Date.now().toString(16)}${Math.random().toString(16).slice(2, 18)}`;
}

function detailMessage(detail: unknown): string {
  if (Array.isArray(detail)) {
    return detail
      .map((d) => (d && typeof d === "object" && "msg" in d ? String((d as { msg: unknown }).msg) : JSON.stringify(d)))
      .join("; ");
  }
  if (detail && typeof detail === "object") {
    const message = (detail as { message?: unknown }).message;
    return typeof message === "string" ? message : JSON.stringify(detail);
  }
  return "";
}

export type ListParams = {
  q?: string;
  status?: string;
  sort?: string;
  page?: number;
  page_size?: number;
  [key: string]: string | number | undefined;
};

export type Page<T> = { items: T[]; total: number };

function buildQuery(params?: Record<string, string | number | boolean | undefined | null>) {
  if (!params) return "";
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  }
  const s = qs.toString();
  return s ? `?${s}` : "";
}

async function request(path: string, init: RequestInit = {}, retry = true): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = getAccessToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  headers.set("X-Request-ID", newRequestId());
  const res = await fetch(`/api${path}`, { ...init, headers, credentials: "same-origin" });
  if (res.status === 401 && retry) {
    const refreshed = await onUnauthorized();
    if (refreshed) return request(path, init, false);
  }
  if (!res.ok) {
    let detail: unknown = res.statusText;
    try {
      const body = await res.json();
      detail = body?.detail ?? body;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, detail, res.headers.get("X-Request-ID") ?? headers.get("X-Request-ID") ?? undefined);
  }
  return res;
}

export async function apiGet<T>(path: string, params?: Record<string, string | number | boolean | undefined>): Promise<T> {
  const res = await request(path + buildQuery(params));
  return (await res.json()) as T;
}

export async function apiList<T>(path: string, params?: ListParams): Promise<Page<T>> {
  const res = await request(path + buildQuery(params));
  const items = (await res.json()) as T[];
  const header = res.headers.get("X-Total-Count");
  return { items, total: header ? Number(header) : items.length };
}

export async function apiPost<T>(path: string, body?: unknown): Promise<T> {
  const res = await request(path, { method: "POST", body: body === undefined ? "{}" : JSON.stringify(body) });
  return (await res.json()) as T;
}

export async function apiUpload<T>(path: string, file: File): Promise<T> {
  const form = new FormData();
  form.append("file", file);
  const res = await request(path, { method: "POST", body: form });
  return (await res.json()) as T;
}

export async function apiDownload(path: string): Promise<Blob> {
  const res = await request(path);
  return res.blob();
}

export async function apiPut<T>(path: string, body: unknown): Promise<T> {
  const res = await request(path, { method: "PUT", body: JSON.stringify(body) });
  return (await res.json()) as T;
}

export async function apiDelete<T>(path: string): Promise<T> {
  const res = await request(path, { method: "DELETE" });
  return (await res.json()) as T;
}

export async function apiPostBlob(path: string, body: unknown): Promise<Blob> {
  const res = await request(path, { method: "POST", body: JSON.stringify(body) });
  return res.blob();
}
