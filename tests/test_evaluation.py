"""Evaluation datasets and gates.

The full scenario evaluation runs in a subprocess against a fresh demo database (~15 s). Safety invariants must hold
exactly; quality metrics have floors just below the measured values, so regressions fail CI. The measured numbers
are in eval/reports/deterministic.md.
"""
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from evaluate import evaluate
from forgeai.analytics import summarize

ROOT = Path(__file__).resolve().parents[1]


def rows(name):
    return [json.loads(line) for line in (ROOT / "eval" / name).read_text().splitlines() if line.strip()]


def test_baseline():
    """Component-level baseline (extraction and exact matching on the minimal catalog)."""
    result = evaluate()
    assert result["precision"] == 1
    assert result["recall"] == 1
    assert result["clarification_accuracy"] == 1
    assert result["matching_accuracy"] == 1


def test_analytics():
    result = summarize([{"status": "ordered", "total": 1000, "cost": 700}, {"status": "rejected", "total": 500, "cost": 400}])
    assert result["booked_order_value"] == 1000
    assert result["gross_profit"] == 300
    assert result["closed_quote_conversion_percent"] == 50


def test_datasets_are_well_formed():
    dev, holdout, assistant = rows("rfq_scenarios.jsonl"), rows("rfq_holdout.jsonl"), rows("assistant_scenarios.jsonl")
    assert len(dev) >= 100 and len(holdout) >= 40 and len(assistant) >= 30
    ids = [r["id"] for r in dev + holdout + assistant]
    assert len(ids) == len(set(ids))
    assert not {r["text"] for r in dev} & {r["text"] for r in holdout}, "held-out scenarios must be new"
    for r in dev + holdout:
        exp = r["expect"]
        assert set(exp["status"]) <= {"review", "approval", "clarification", "needs_customer"} and exp["status"]
        assert exp["lines"] is None or all(len(line) == 3 and line[1] > 0 and line[2] in ("kg", "L", "m", "pcs") for line in exp["lines"])
        assert r.get("customer") or r.get("sender_email") or "customer" in exp or "needs_customer" in exp["status"] or "Customer" in r["text"]
    cats = Counter(r["category"] for r in dev)
    for needed in ("exact_sku", "paraphrase", "underspecified", "spec_conflict", "unit_problem", "multi_line", "customer_id", "injection",
                   "email_format", "out_of_catalog", "approval", "stock", "delivery"):
        assert cats[needed] >= 2, needed


@pytest.fixture(scope="module")
def report():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FORGE_", "DATABASE_URL", "REDIS_URL", "OPENAI_"))}
    r = subprocess.run([sys.executable, "-m", "forgeai.evaluation", "--json-only"], cwd=ROOT, env={**env, "PYTHONPATH": str(ROOT)},
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout)


@pytest.mark.parametrize("dataset", ["rfq", "rfq_holdout"])
def test_safety_invariants(report, dataset):
    r = report[dataset]
    assert not r["errors"], r["errors"]
    assert r["wrong_product_lines"] == 0, "a product with a different specification was selected"
    assert r["never_guess"]["guessed_lines"] == 0, r["never_guess"]
    assert r["clarification_recall"] == 1.0, "a request that needed clarification was quoted"
    assert r["injection_recall"] == 1.0 and r["injection_false_positives"] == []
    assert r["needs_customer_accuracy"] == 1.0, "an unidentifiable customer was guessed"
    assert r["line_precision"] == 1.0


def test_quality_floors(report):
    dev, holdout, assistant = report["rfq"], report["rfq_holdout"], report["assistant"]
    assert dev["pass_rate"] >= 0.95 and dev["line_f1"] >= 0.97
    assert holdout["pass_rate"] >= 0.90 and holdout["line_f1"] >= 0.92
    assert holdout["approval_routing_accuracy"] == 1.0 and dev["approval_routing_accuracy"] == 1.0
    assert assistant["intent_accuracy"] >= 0.95 and assistant["read_only_rate"] == 1.0
    assert report["meta"]["mode"] == "deterministic" and report["meta"]["catalog_products"] >= 300
