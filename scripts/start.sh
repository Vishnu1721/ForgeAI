#!/usr/bin/env bash
# One-command local startup for ForgeAI (Docker Compose).
#
#   ./scripts/start.sh            # lite: API (SQLite) + web UI, ~0.2 GB RAM (measured)
#   ./scripts/start.sh full       # PostgreSQL, Redis, Temporal + worker, mock ERP/CRM, Mailpit, API, web, ~0.6 GB RAM (measured)
#   ./scripts/start.sh full --observability   # also Jaeger and Prometheus
#   ./scripts/start.sh stop       # stop everything (data volumes are kept)
#   ./scripts/start.sh reset      # stop everything and delete the local data volumes (asks first)
set -euo pipefail
cd "$(dirname "$0")/.."

profile="${1:-lite}"
shift || true
observability=false
for arg in "$@"; do
  case "$arg" in
    --observability) observability=true ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

command -v docker >/dev/null || { echo "Docker is required: https://docs.docker.com/get-docker/" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is not running. Start Docker Desktop and try again." >&2; exit 1; }
all=(--profile lite --profile full --profile observability)

case "$profile" in
  stop)
    docker compose "${all[@]}" down
    exit 0 ;;
  reset)
    read -r -p "Delete the local ForgeAI database volumes (demo data is re-seeded on next start)? [y/N] " yn
    [[ "$yn" =~ ^[Yy]$ ]] && docker compose "${all[@]}" down -v
    exit 0 ;;
  lite|full) ;;
  *) echo "Usage: $0 [lite|full|stop|reset] [--observability]" >&2; exit 2 ;;
esac

# The two API variants share the network alias "api": stop the other profile first.
other=$([ "$profile" = lite ] && echo full || echo lite)
docker compose --profile "$other" --profile observability down --remove-orphans >/dev/null 2>&1 || true

args=(--profile "$profile")
if $observability; then
  args+=(--profile observability)
  export OTEL_EXPORTER_OTLP_ENDPOINT="${OTEL_EXPORTER_OTLP_ENDPOINT:-http://jaeger:4318}"
fi

echo "Starting ForgeAI ($profile)…"
docker compose "${args[@]}" up --build -d --wait --wait-timeout 300

svc=$([ "$profile" = lite ] && echo api-lite || echo api)
web="http://localhost:${FORGE_WEB_PORT:-3000}"
api="http://localhost:${FORGE_API_PORT:-8000}"
cat <<EOF

ForgeAI is running ($profile profile).

  Web UI        $web   (click a demo role on the sign-in page)
  API           $api   (OpenAPI docs: $api/docs, health: $api/healthz)
EOF
if [ "$profile" = full ]; then
  cat <<EOF
  Temporal UI   http://localhost:8233
  Mailpit       http://localhost:8025   (captured quotation emails; nothing is sent to real recipients)
  Mock ERP/CRM  http://localhost:8101 / http://localhost:8102 (local stand-ins, not vendor systems)
EOF
fi
if $observability; then
  cat <<EOF
  Jaeger        http://localhost:16686
  Prometheus    http://localhost:9090
EOF
fi
cat <<EOF

Logs: docker compose --profile $profile logs -f $svc   Stop: ./scripts/start.sh stop
EOF
