/**
 * Browser session handling.
 *
 * The short-lived JWT access token is held in memory only (never in localStorage), which limits
 * exposure to XSS. The refresh token is an httpOnly, SameSite=Strict cookie scoped to /api/auth that
 * JavaScript cannot read; it restores the session after a reload and rotates on every refresh.
 */
export type StoredSession = { token: string; label: string; expiresAt?: number };

type Listener = () => void;
const listeners = new Set<Listener>();
let current: StoredSession | null = null;
let bootstrapped = false;
let refreshing: Promise<boolean> | null = null;

export function readSession(): StoredSession | null {
  return current;
}

export function writeSession(session: StoredSession | null) {
  current = session;
  listeners.forEach((l) => l());
}

export function subscribeSession(listener: Listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getAccessToken(): string | null {
  return current?.token ?? null;
}

type TokenResponse = { access_token: string; expires_at: number; user: { email: string; name: string } };

function store(r: TokenResponse) {
  writeSession({ token: r.access_token, label: r.user.name || r.user.email, expiresAt: r.expires_at });
}

/** Exchange the httpOnly refresh cookie for a new access token (single-flight). */
export function refreshSession(): Promise<boolean> {
  if (!refreshing) {
    refreshing = fetch("/api/auth/refresh", { method: "POST", credentials: "same-origin" })
      .then(async (res) => {
        if (!res.ok) return false;
        store((await res.json()) as TokenResponse);
        return true;
      })
      .catch(() => false)
      .finally(() => {
        refreshing = null;
      });
  }
  return refreshing;
}

/** Restore a session from the refresh cookie once per page load. */
export async function bootstrapSession(): Promise<void> {
  if (bootstrapped) return;
  bootstrapped = true;
  if (!current) await refreshSession();
}

export async function login(email: string, password: string): Promise<void> {
  const res = await fetch("/api/auth/login", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  if (!res.ok) {
    let detail = "Sign-in failed";
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : detail;
    } catch {
      /* ignore */
    }
    throw new Error(res.status === 429 ? "Too many attempts. Please wait a minute and try again." : detail);
  }
  store((await res.json()) as TokenResponse);
}

export async function logout(): Promise<void> {
  const token = getAccessToken();
  try {
    if (token) await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin", headers: { Authorization: `Bearer ${token}` } });
  } finally {
    writeSession(null);
  }
}

/** Called on HTTP 401. Returns true when a retry with a new token is worthwhile. */
export async function onUnauthorized(): Promise<boolean> {
  const ok = await refreshSession();
  if (!ok) writeSession(null);
  return ok;
}
