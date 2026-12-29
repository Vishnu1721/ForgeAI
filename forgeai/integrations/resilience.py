"""HTTP resilience for enterprise integrations: timeouts, bounded retries with backoff, and circuit breakers.

Retries are limited to safe requests: GET, or writes that carry an ``Idempotency-Key`` (the server deduplicates).
Credentials are sent as headers and never included in errors or logs.
"""
from __future__ import annotations

import logging
import random
import threading
import time
from typing import Any, Callable

import httpx

log = logging.getLogger("forgeai.integrations")


class IntegrationError(Exception):
    """kind: timeout | unavailable | circuit_open | auth | rejected | protocol | not_configured"""

    def __init__(self, system: str, kind: str, message: str, status: int | None = None):
        super().__init__(f"{system}: {message}")
        self.system, self.kind, self.status, self.message = system, kind, status, message

    @property
    def retryable(self) -> bool:
        return self.kind in ("timeout", "unavailable")

    def as_dict(self) -> dict[str, Any]:
        return {"system": self.system, "kind": self.kind, "status": self.status, "message": self.message}


class CircuitBreaker:
    """closed → (``threshold`` consecutive failures) → open → (after ``reset_seconds``) → half_open → one probe.

    A successful probe closes the circuit; a failed probe opens it again. While open, calls fail fast without network I/O.
    """

    def __init__(self, name: str, threshold: int = 5, reset_seconds: float = 30.0, clock: Callable[[], float] = time.monotonic):
        self.name, self.threshold, self.reset_seconds, self.clock = name, threshold, reset_seconds, clock
        self.lock = threading.Lock()
        self.state, self.failures, self.opened_at, self.probe_in_flight = "closed", 0, 0.0, False
        self.total_failures = self.total_rejections = 0

    def allow(self) -> bool:
        with self.lock:
            if self.state == "open" and self.clock() - self.opened_at >= self.reset_seconds:
                self.state, self.probe_in_flight = "half_open", False
            if self.state == "closed":
                return True
            if self.state == "half_open" and not self.probe_in_flight:
                self.probe_in_flight = True
                return True
            self.total_rejections += 1
            return False

    def success(self) -> None:
        with self.lock:
            if self.state != "closed":
                log.info("circuit %s closed", self.name)
            self.state, self.failures, self.probe_in_flight = "closed", 0, False

    def failure(self) -> None:
        with self.lock:
            self.failures += 1
            self.total_failures += 1
            if self.state == "half_open" or self.failures >= self.threshold:
                if self.state != "open":
                    log.warning("circuit %s opened after %d failures", self.name, self.failures)
                self.state, self.opened_at, self.probe_in_flight = "open", self.clock(), False

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            retry_in = max(0.0, self.reset_seconds - (self.clock() - self.opened_at)) if self.state == "open" else 0.0
            return {"state": self.state, "consecutive_failures": self.failures, "threshold": self.threshold,
                    "reset_seconds": self.reset_seconds, "retry_in_seconds": round(retry_in, 1),
                    "total_failures": self.total_failures, "rejected_calls": self.total_rejections}


class ResilientClient:
    """Thin wrapper over a pooled ``httpx.Client`` with connect/read timeouts.

    An injected client (tests: ``httpx.MockTransport`` or a Starlette TestClient) brings its own timeout settings.
    """

    def __init__(self, system: str, base_url: str, headers: dict[str, str], breaker: CircuitBreaker, *, timeout: float = 5.0,
                 connect_timeout: float = 2.0, retries: int = 2, backoff: float = 0.2, client: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.system, self.breaker, self.retries, self.backoff, self.sleep = system, breaker, retries, backoff, sleep
        self.timeout = httpx.Timeout(timeout, connect=connect_timeout)
        self.client = client or httpx.Client(base_url=base_url, timeout=self.timeout)
        self.headers = headers
        self.base_url = base_url

    def request(self, method: str, path: str, *, params: dict | None = None, json: Any = None, idempotency_key: str | None = None,
                use_breaker: bool = True, retry: bool | None = None) -> dict[str, Any]:
        """Traced request (one span covering retries; httpx child spans per attempt) with outcome metrics."""
        from forgeai.observability import metrics, tracing

        started = time.perf_counter()
        outcome = "ok"
        with tracing.span(f"integration.{self.system} {method.upper()}", **{"forgeai.system": self.system, "http.request.method": method.upper(),
                                                                             "forgeai.idempotent": idempotency_key is not None}) as span:
            try:
                return self._request(method, path, params=params, json=json, idempotency_key=idempotency_key, use_breaker=use_breaker, retry=retry)
            except IntegrationError as exc:
                outcome = exc.kind
                tracing.set_error(span, exc.kind)
                raise
            finally:
                span.set_attribute("forgeai.outcome", outcome)
                metrics.INTEGRATION_CALLS.labels(self.system, method.upper(), outcome).inc()
                metrics.INTEGRATION_LATENCY.labels(self.system).observe(time.perf_counter() - started)
                metrics.CIRCUIT_OPEN.labels(self.system).set(1 if self.breaker.state == "open" else 0)

    def _request(self, method: str, path: str, *, params: dict | None = None, json: Any = None, idempotency_key: str | None = None,
                 use_breaker: bool = True, retry: bool | None = None) -> dict[str, Any]:
        headers = dict(self.headers)
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        retryable = (method.upper() == "GET" or idempotency_key is not None) if retry is None else retry
        attempts = 1 + (self.retries if retryable else 0)
        last: IntegrationError | None = None
        for attempt in range(1, attempts + 1):
            if use_breaker and not self.breaker.allow():
                raise IntegrationError(self.system, "circuit_open", "circuit open; failing fast")
            try:
                resp = self.client.request(method, path, params=params, json=json, headers=headers)  # timeouts set on the client
            except httpx.TimeoutException:
                last = IntegrationError(self.system, "timeout", f"{method} {path} timed out")
            except httpx.TransportError as exc:
                last = IntegrationError(self.system, "unavailable", f"{method} {path} failed: {type(exc).__name__}")
            else:
                if resp.status_code in (401, 403):
                    if use_breaker:
                        self.breaker.success()  # reachable; credentials are a configuration problem, not an outage
                    raise IntegrationError(self.system, "auth", f"{method} {path} rejected credentials", resp.status_code)
                if resp.status_code == 429 or resp.status_code >= 500:
                    last = IntegrationError(self.system, "unavailable", f"{method} {path} returned {resp.status_code}", resp.status_code)
                elif resp.status_code >= 400:
                    if use_breaker:
                        self.breaker.success()
                    raise IntegrationError(self.system, "rejected", f"{method} {path} returned {resp.status_code}: {_detail(resp)}", resp.status_code)
                else:
                    if use_breaker:
                        self.breaker.success()
                    try:
                        return resp.json()
                    except ValueError as exc:
                        raise IntegrationError(self.system, "protocol", f"{method} {path} returned invalid JSON") from exc
            if use_breaker:
                self.breaker.failure()
            log.warning("%s %s %s attempt %d/%d failed: %s", self.system, method, path, attempt, attempts, last.kind)
            if attempt < attempts:
                self.sleep(self.backoff * (2 ** (attempt - 1)) * (0.5 + random.random()))
        assert last is not None
        raise last


def _detail(resp: httpx.Response) -> str:
    try:
        detail = resp.json().get("detail")
    except Exception:
        detail = None
    return str(detail)[:200] if detail else resp.reason_phrase
