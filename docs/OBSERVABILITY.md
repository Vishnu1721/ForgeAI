# Observability

Everything runs locally with no accounts: structured logs on stderr, Prometheus metrics at `/metrics`, and
OpenTelemetry traces exported to Jaeger when an endpoint is configured.

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318 docker compose --profile observability up -d
# Jaeger UI  http://localhost:16686   (service forgeai-api; forgeai-worker with --profile full)
# Prometheus http://localhost:9090    (e.g. rate(forgeai_http_requests_total[5m]))
```

Without Docker, run Jaeger alone (`docker run -p 16686:16686 -p 4318:4318 jaegertracing/jaeger:2.23.0`) and start the
API with `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318`.

## Correlation

* Every response carries `X-Request-ID` and `X-Trace-ID`.
  * A caller-supplied `X-Request-ID` is kept only if it is 8–128 safe characters (`[A-Za-z0-9._:-]`); otherwise a
    new one is generated. This prevents log injection.
  * The frontend sends a fresh id per call and shows it as "Reference …" in error messages and toasts.
* The request id, trace and span ids, tenant, actor and role are attached to every log line written during the
  request (`forgeai/observability/context.py`), including lines from worker threads.
* Audit entries store the `request_id`, so an audit row, its log lines and its trace can be joined.
* W3C `traceparent` is propagated to the ERP/CRM (httpx) and into Temporal workflows and activities (SDK tracing
  interceptor). Sending a quote yields one trace: API → `StartWorkflow` → worker `RunWorkflow` → `send_quotation` →
  `deliver_message` → `email.deliver`. This was verified against Jaeger 2.23.

## Logs (`forgeai/observability/logs.py`)

* `FORGE_LOG_FORMAT=json` (default in production and in compose) prints one JSON object per line on stderr. `text`
  is the default for local development. Set the level with `FORGE_LOG_LEVEL`.
* Each request emits one access line from `forgeai.http`, with method, **route template**, status and `duration_ms`.
  uvicorn's raw-path access log is silenced. Workflow runs log their outcome and duration.
* **Redaction** happens on every record, in both formats, before formatting:
  * keys such as `password`, `secret`, `token`, `authorization`, `api_key`, `cookie` and `credential` become `[REDACTED]`
    (token counts are kept);
  * values are masked: bearer/basic credentials, JWTs, `sk-…` keys, GitHub tokens, PEM private keys, `password=…`
    pairs and URL passwords (`postgresql://user:[REDACTED]@host`). Exception tracebacks are redacted too.
  * Tests cover login attempts (no password or token in any log line) and nested extras.
* Request bodies, RFQ text, prompts and email bodies are not logged.

## Metrics (`GET /metrics`, `forgeai/observability/metrics.py`)

| Metric | Labels |
|---|---|
| `forgeai_http_requests_total`, `forgeai_http_request_duration_seconds`, `forgeai_http_requests_in_flight` | method, route template, status |
| `forgeai_rfq_workflow_runs_total`, `forgeai_rfq_workflow_duration_seconds` | channel, outcome (review, approval, clarification, needs_customer, http_5xx) |
| `forgeai_agent_node_duration_seconds` | node, status (ok, error, interrupted) |
| `forgeai_llm_requests_total`, `forgeai_llm_tokens_total`, `forgeai_llm_request_duration_seconds` | purpose, outcome / kind |
| `forgeai_mcp_tool_calls_total`, `forgeai_mcp_tool_duration_seconds` | tool, status, transport |
| `forgeai_integration_requests_total`, `..._duration_seconds`, `forgeai_integration_circuit_open` | system, method, outcome |
| `forgeai_email_deliveries_total` | status (sent, failed, dead, blocked, duplicate, simulated) |
| `forgeai_business_events_total` | audited action (approve, send, order_ship, policy_update, ...) |
| `forgeai_assistant_messages_total` | intent, planner |
| `forgeai_quotes`, `forgeai_outbox_messages`, `forgeai_workflow_runs` (gauges read at scrape time) | status |

* Labels are bounded: route templates, never raw paths. There are no tenant, user, customer or id labels.
* Access: open in development. With `FORGE_METRICS_TOKEN` set, scrapes need `Authorization: Bearer <token>`. In
  production the endpoint returns 404 unless a token is configured.

Useful queries:

```promql
histogram_quantile(0.95, sum by (le, route) (rate(forgeai_http_request_duration_seconds_bucket[5m])))
sum by (outcome) (rate(forgeai_rfq_workflow_runs_total[1h]))
sum(rate(forgeai_llm_tokens_total[1h])) by (kind)
max by (system) (forgeai_integration_circuit_open)
forgeai_outbox_messages{status=~"failed|dead"}
```

## Traces (`forgeai/observability/tracing.py`)

* On by default (`FORGE_OTEL_ENABLED=false` disables it). Spans are exported only when `OTEL_EXPORTER_OTLP_ENDPOINT`
  is set (OTLP/HTTP, batched); `FORGE_OTEL_CONSOLE=true` prints them.
* Automatic spans: FastAPI server spans (`/healthz`, `/readyz` and `/metrics` excluded), httpx client spans and
  SQLAlchemy statements (`FORGE_OTEL_SQL=false` to disable).
* Manual spans:

  | Span | Attributes |
  |---|---|
  | `rfq.workflow` | channel, outcome, quote id |
  | `agent.node <name>` | one per graph node |
  | `llm.chat` | `gen_ai.*` model and token usage |
  | `mcp.tool <tool>` | |
  | `integration.<system> <METHOD>` | outcome, idempotent; covers retries, with one httpx child span per attempt |
  | `email.deliver` | |
  | `assistant.turn` | intent, planner, tool count |

* **Privacy:** attributes are ids, counts, statuses and timings. There are no RFQ texts, prompts, completions,
  emails, prices, actors or credentials (tested). SQL spans show statements with bind placeholders, not values.

## Limitations

* Gauges read from the database at scrape time aggregate all tenants. There are no per-tenant dashboards.
* No Grafana dashboards or alert rules are shipped; the queries above are a starting point.
* Log shipping and retention are left to the platform (stderr → container runtime).
* Worker log lines carry trace ids but not the originating HTTP request id; join them through the trace.
