/**
 * Browser session storage for the API access token.
 *
 * Phase 1 uses the backend's development demo tokens (explicitly labelled in the UI).
 * The token never leaves this origin and is sent only as an Authorization header.
 */
const KEY = "forgeai.session";

export type StoredSession = { token: string; label: string };

type Listener = () => void;
const listeners = new Set<Listener>();

export function readSession(): StoredSession | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(KEY);
    return raw ? (JSON.parse(raw) as StoredSession) : null;
  } catch {
    return null;
  }
}

export function writeSession(session: StoredSession | null) {
  if (session) window.localStorage.setItem(KEY, JSON.stringify(session));
  else window.localStorage.removeItem(KEY);
  listeners.forEach((l) => l());
}

export function subscribeSession(listener: Listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function getAccessToken(): string | null {
  return readSession()?.token ?? null;
}

/** Called on HTTP 401. Returns true when a retry with a new token is worthwhile. */
export async function onUnauthorized(): Promise<boolean> {
  writeSession(null);
  return false;
}
