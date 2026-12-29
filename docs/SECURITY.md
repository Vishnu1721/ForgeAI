# Security model

## Authentication

* **Passwords** are hashed with argon2id (`argon2-cffi`). Policy: 12–256 characters mixing at least three
  character classes. Hashes are upgraded transparently when the library's parameters change.
* **Access tokens** are HS256 JWTs (`iss=forgeai`, `aud=forgeai-api`, `typ=access`, 15-minute expiry, unique `jti`).
  On every request the user, role and tenant are re-read from the database, so deactivation and role changes apply
  immediately.
* **Refresh tokens** are opaque random strings, and only their SHA-256 digest is stored. They are delivered as an
  `HttpOnly; SameSite=Strict; Path=/api/auth` cookie (`Secure` in production), rotated on every use, and grouped in
  families. Replaying a rotated token revokes the whole family (theft detection).
* **Logout** revokes the refresh family and deny-lists the access token's `jti` in Redis until it would expire.
* **Brute-force protection:** a per-IP and per-email login rate limit, and a 15-minute lockout after 5 failed attempts.
  Every failure returns the same message, so accounts can't be enumerated, and it is audited.
* The frontend keeps the access token **in memory only** and restores sessions through the refresh cookie.
  It clears all cached data on sign-out.

### Development accounts

When `FORGE_ENV` is not `production`, seeding creates `sales@`, `manager@` and `admin@<tenant>.example` for
the tenants `demo`, `other` (and `harbor` with the demo profile). The password is `FORGE_SEED_PASSWORD`, or
`ForgeAI-Demo-2026!` in development. The legacy demo bearer tokens (`demo-sales`, `demo-manager`, `other-sales`) are
accepted only while `FORGE_DEMO_AUTH=true` outside production. In production they are **always** rejected,
and no seed users are created unless `FORGE_SEED_PASSWORD` is set. Create the first admin with
`python -m forgeai.tools.users create --tenant <slug> --email ... --role admin --name ...`.

## Authorization (RBAC)

| Permission | Sales | Manager | Admin |
|---|:-:|:-:|:-:|
| Create RFQs, review/send/accept/reject quotes | ✓ | ✓ | ✓ |
| Approve quotes routed to manager approval | | ✓ | ✓ |
| See internal cost, margins, gross profit (`cost:read`) | | ✓ | ✓ |
| Change product costs and pricing policy | | ✓ | ✓ |
| Read the full tenant audit log | own actions | ✓ | ✓ |
| Manage users and roles | | | ✓ |

* **Four-eyes rule:** a manager cannot approve a quotation they submitted.
* Agents never approve quotations. Approval is an explicit, audited human action.
* Users without `cost:read` get responses with every `cost`/`margin` field removed, and cannot sort by cost.
  Customer-facing documents (email/quotation text) never contain cost data (tested).
* Admins cannot change their own role or deactivate themselves.

## Tenant isolation

The tenant comes only from the authenticated principal, never from request parameters. Every query filters on
`tenant_id`, and cross-tenant identifiers return `404` (not `403`) to avoid confirming existence. Tests cover
reads, writes, approvals and user management across tenants.

## Hardening

* Production guard: startup fails without a 32+ character `JWT_SECRET`, with demo auth enabled, or with wildcard
  or non-HTTPS CORS origins. API docs are hidden in production unless `FORGE_PUBLIC_DOCS=true`.
* CORS is off by default (the Next.js proxy is same-origin). Only explicitly listed origins are allowed.
* Response headers: `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, and `Cache-Control: no-store`
  plus a restrictive CSP on API responses. HSTS is added in production.
* Request bodies over 3 MiB get `413`. Uploads must be ≤ 2 MiB and their content must match the extension
  (PDF magic bytes, XLSX zip signature, no NUL bytes in text). Archives have expanded-size and entry-count limits.
* Per-user API rate limit (`FORGE_RATE_LIMIT_PER_MINUTE`) backed by Redis.
* Security-relevant events are written to `audit_logs` with actor, role, IP and details: logins, failures,
  refresh-token reuse, logout, user changes, pricing and cost changes, and quote transitions.
* Secrets come only from environment variables. `.env*` files, database files and keys are git-ignored.
