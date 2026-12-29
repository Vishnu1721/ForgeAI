"""Prometheus metrics.

Label values are bounded: HTTP routes use the matched route *template* (``/api/quotes/{quote_id}``), never raw paths;
tool, node, system and action names come from fixed sets in code. No tenant, user, customer or free-text labels.
"""
from __future__ import annotations

import logging

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily

log = logging.getLogger("forgeai.metrics")
REGISTRY = CollectorRegistry(auto_describe=True)
LATENCY = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)
SLOW = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 90)

HTTP_REQUESTS = Counter("forgeai_http_requests_total", "HTTP requests", ["method", "route", "status"], registry=REGISTRY)
HTTP_LATENCY = Histogram("forgeai_http_request_duration_seconds", "HTTP request latency", ["method", "route"], buckets=LATENCY, registry=REGISTRY)
HTTP_IN_FLIGHT = Gauge("forgeai_http_requests_in_flight", "HTTP requests being served", registry=REGISTRY)

RFQ_RUNS = Counter("forgeai_rfq_workflow_runs_total", "RFQ agent workflow runs by outcome", ["channel", "outcome"], registry=REGISTRY)
RFQ_LATENCY = Histogram("forgeai_rfq_workflow_duration_seconds", "RFQ agent workflow duration", ["channel"], buckets=SLOW, registry=REGISTRY)
AGENT_NODE = Histogram("forgeai_agent_node_duration_seconds", "Agent graph node duration", ["node", "status"], buckets=LATENCY, registry=REGISTRY)

LLM_REQUESTS = Counter("forgeai_llm_requests_total", "LLM API calls", ["purpose", "outcome"], registry=REGISTRY)
LLM_TOKENS = Counter("forgeai_llm_tokens_total", "LLM tokens", ["kind"], registry=REGISTRY)
LLM_LATENCY = Histogram("forgeai_llm_request_duration_seconds", "LLM API call latency", ["purpose"], buckets=SLOW, registry=REGISTRY)

MCP_CALLS = Counter("forgeai_mcp_tool_calls_total", "MCP tool calls", ["tool", "status", "transport"], registry=REGISTRY)
MCP_LATENCY = Histogram("forgeai_mcp_tool_duration_seconds", "MCP tool latency", ["tool"], buckets=LATENCY, registry=REGISTRY)

INTEGRATION_CALLS = Counter("forgeai_integration_requests_total", "ERP/CRM requests by outcome", ["system", "method", "outcome"], registry=REGISTRY)
INTEGRATION_LATENCY = Histogram("forgeai_integration_request_duration_seconds", "ERP/CRM request latency incl. retries", ["system"],
                                buckets=LATENCY, registry=REGISTRY)
CIRCUIT_OPEN = Gauge("forgeai_integration_circuit_open", "1 while a system's circuit breaker is open", ["system"], registry=REGISTRY)

EMAIL = Counter("forgeai_email_deliveries_total", "Email delivery attempts by result", ["status"], registry=REGISTRY)
BUSINESS = Counter("forgeai_business_events_total", "Audited business events (approve, send, order_ship, policy_update, ...)", ["action"],
                   registry=REGISTRY)
ASSISTANT = Counter("forgeai_assistant_messages_total", "Sales assistant turns", ["intent", "planner"], registry=REGISTRY)


class StateCollector:
    """Point-in-time gauges read from the database at scrape time (aggregated over tenants)."""

    def describe(self):
        return []

    def collect(self):
        from sqlalchemy import func, select

        from forgeai import models as m
        from forgeai.db import session_scope

        quotes = GaugeMetricFamily("forgeai_quotes", "Quotations by status", labels=["status"])
        outbox = GaugeMetricFamily("forgeai_outbox_messages", "Outbox messages by status", labels=["status"])
        runs = GaugeMetricFamily("forgeai_workflow_runs", "Workflow runs by status", labels=["status"])
        try:
            with session_scope() as session:
                for status, n in session.execute(select(m.Quote.status, func.count()).group_by(m.Quote.status)):
                    quotes.add_metric([status], n)
                for status, n in session.execute(select(m.OutboxMessage.status, func.count()).group_by(m.OutboxMessage.status)):
                    outbox.add_metric([status or "unknown"], n)
                for status, n in session.execute(select(m.WorkflowRun.status, func.count()).group_by(m.WorkflowRun.status)):
                    runs.add_metric([status], n)
        except Exception as exc:  # the scrape must not fail because the database is briefly unavailable
            log.warning("state metrics unavailable: %s", type(exc).__name__)
            return
        yield quotes
        yield outbox
        yield runs


REGISTRY.register(StateCollector())


def render() -> bytes:
    return generate_latest(REGISTRY)


def outcome_bucket(status_code: int) -> str:
    return str(status_code)
