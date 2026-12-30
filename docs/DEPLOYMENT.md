# Deployment and operations

## One-command local start

Requirements: Docker Desktop (or Docker Engine with Compose v2.20+). Nothing else, and no API keys.

```bash
./scripts/start.sh               # lite
./scripts/start.sh full          # full stack
./scripts/start.sh full --observability
./scripts/smoke.sh               # RFQ → approval → send → accept → order → ship → deliver, through the web proxy
./scripts/start.sh stop          # keep data
./scripts/start.sh reset         # delete local volumes (asks first)
```

| Profile | Services | Memory (measured) | Use |
|---|---|---|---|
| `lite` | `api-lite` (SQLite, in-process cache and rate limits, inline workflow engine, simulated ERP/CRM/email), `web` | ~0.2 GB | Demos, UI work, low-RAM machines |
| `full` | `db` (PostgreSQL 17 + pgvector), `redis`, `api`, `web`, `temporal`, `worker`, `mock-erp`, `mock-crm`, `mailpit` | ~0.6 GB | The production-shaped topology |
| `observability` (add-on) | `jaeger`, `prometheus` | not measured | Traces and metrics |

Memory figures are `docker stats` totals after a smoke test on an Apple-silicon Mac. First builds take a few minutes; later starts take 20–60 s.

| URL | What |
|---|---|
| http://localhost:3000 | Web app. The sign-in page offers demo roles. |
| http://localhost:8000/docs | OpenAPI (disabled in production unless `FORGE_PUBLIC_DOCS=true`) |
| http://localhost:8233 | Temporal UI (full) |
| http://localhost:8025 | Mailpit: every email ForgeAI "sends" (full) |
| http://localhost:8101, :8102 | Mock ERP and CRM: local stand-ins, not vendor systems (full) |
| http://localhost:16686, :9090 | Jaeger, Prometheus (observability) |

All ports bind to `127.0.0.1`. Compose reads an optional `.env` file in the repository root for the variables it interpolates (see `.env.example`). It isn't required.

The API's healthcheck calls `/readyz`, which applies migrations and seeds an empty database. "Healthy" therefore means ready, and the worker waits for it.

## Without Docker

```bash
python3.12 -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
uvicorn app:app --reload                              # http://localhost:8000, SQLite ./forgeai.db (migrated and seeded)
cd frontend && npm ci && npm run dev                  # http://localhost:3000, proxies /api to FORGE_API_URL (default :8000)
docker compose up -d db redis                         # optional: PostgreSQL + Redis for local development
export DATABASE_URL=postgresql://forgeai:forgeai-local-only@127.0.0.1:5432/forgeai REDIS_URL=redis://127.0.0.1:6379/0
```

## Configuration

Every setting is an environment variable; `.env.example` documents each one. The ones that matter most:

| Variable | Default | Notes |
|---|---|---|
| `FORGE_ENV` | `development` | `production` enables the guard below |
| `DATABASE_URL` | unset → SQLite `FORGE_DB` | `postgresql://…`. PostgreSQL is required for multi-instance deployments. |
| `REDIS_URL` | unset → in-process | Shared cache and rate limits across instances |
| `JWT_SECRET` | ephemeral in development | 32+ random characters; required in production |
| `FORGE_SEED` | `minimal` (compose: `demo`) | `none` in production |
| `FORGE_DEMO_AUTH` | `true` | Demo bearer tokens; must be `false` in production |
| `FORGE_LLM_PROVIDER` | `openai` | Select `openai` or `groq` for structured extraction and assistant planning. |
| `OPENAI_API_KEY` | unset | Optional OpenAI credential. Without the selected key, deterministic paths are used. |
| `GROQ_API_KEY` | unset | Optional Groq credential (never forwarded to OpenAI). |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Groq model supporting strict structured outputs. |
| `TEMPORAL_ADDRESS` | unset → inline engine | Compose `full` sets `temporal:7233` |
| `FORGE_ERP_URL`, `FORGE_CRM_URL` | unset → database is the system of record | Compose `full` points them at the mock services |
| `FORGE_EMAIL_MODE` | `simulated` (compose `full`: `smtp` to Mailpit) | SMTP is limited to `FORGE_SMTP_ALLOWED_HOSTS` (local hosts) |
| `FORGE_METRICS_TOKEN` | unset | Required to read `/metrics` in production |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | OTLP/HTTP trace export |

## Production checklist

ForgeAI hasn't been deployed to a public environment. This checklist is what the code enforces or expects.

1. **Set `FORGE_ENV=production`.** The API refuses to start when `JWT_SECRET` is shorter than 32 characters, when `FORGE_DEMO_AUTH` is enabled, or when `FORGE_CORS_ORIGINS` contains `*` or plain-http origins. In production, refresh cookies are `Secure`, OpenAPI docs are off and `/metrics` needs a token.
2. **Bootstrap without demo data.** Set `FORGE_SEED=none`, then:
   ```bash
   docker compose --profile full exec api python -m forgeai.tools.users tenant create --slug acme --name "Acme Industrial"
   docker compose --profile full exec api python -m forgeai.tools.users create --tenant acme --email admin@acme.example --role admin --name "Ada Admin"
   ```
   The second command prompts for a password; set `FORGE_NEW_USER_PASSWORD` to automate it. This flow was verified on the `lite` profile in production mode: the demo token returned 401, `/docs` and `/metrics` returned 404, and the admin login worked.
3. **Use secrets management.** Keep `JWT_SECRET`, database credentials, `OPENAI_API_KEY` and `GROQ_API_KEY` out of files in the repository; `.env` is git-ignored and CI scans the whole history with gitleaks. Change `POSTGRES_PASSWORD` from the compose default.
4. **Terminate TLS** in front of `web` (and of `api`, if exposed). Only `web` needs to be public; it proxies `/api`.
5. **Run migrations as a deploy step.** Run `alembic upgrade head` and set `FORGE_AUTO_MIGRATE=false` when you run several API replicas.
6. **Use real integrations only through new adapters.** The ERP/CRM adapters speak the mock services' API. Connecting a real ERP or CRM means writing an adapter against its API; none is included.
7. **Real email is not supported.** SMTP delivery is restricted to allowlisted local capture hosts by design. Sending to customers would need a provider integration and a review of the approval gate.
8. **Back up the database.** See [DATABASE.md](DATABASE.md) for `pg_dump` and restore. Temporal's dev server (SQLite) isn't for production; use a Temporal cluster or Temporal Cloud.

## CI (`.github/workflows/ci.yml`)

| Job | What it checks |
|---|---|
| `lint` | ruff (pyflakes and syntax), compileall, shell syntax, compose config for every profile |
| `test` | pytest on SQLite with coverage, the legacy unit eval, the scenario evaluation (uploaded as an artifact) |
| `postgres` | pytest on PostgreSQL 17 + pgvector and Redis, including migration checks |
| `frontend` | eslint, tsc, `next build` |
| `e2e` | Playwright: end-to-end workflows, axe WCAG 2 A/AA on every page, keyboard, mobile viewport |
| `security` | gitleaks over the full git history; pip-audit; `npm audit --audit-level=high` |
| `docker` | Builds the images, starts the `lite` stack with `./scripts/start.sh`, runs `./scripts/smoke.sh` |

Dependabot (`.github/dependabot.yml`) proposes weekly pip and npm updates and monthly Actions and Docker updates.

There is one reviewed exception in the pip-audit step: CVE-2026-137940 in Pillow's `ImageMath`. No fixed release exists, and ForgeAI never calls `ImageMath`; Pillow is only a ReportLab dependency. Remove the ignore once Pillow ships a fix.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `port is already allocated` | Another service is using 3000, 8000, 5432 or 6379. Set `FORGE_WEB_PORT` or `FORGE_API_PORT`, or stop the other service. |
| `api` unhealthy on first start | Check `docker compose --profile full logs api`. The first `/readyz` call migrates and seeds, which can take up to a minute on slow disks. |
| Temporal won't start after an upgrade | `./scripts/start.sh reset` (dev server data only) |
| Sign-in fails after restarting the API | Without `JWT_SECRET`, development uses a per-process secret, so tokens die on restart. Sign in again. |
