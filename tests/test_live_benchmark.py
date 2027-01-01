"""Offline contract tests for benchmark scoring; never call a provider."""
from copy import deepcopy
from contextlib import redirect_stdout
from io import StringIO
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase

from scripts.benchmark_live_llm import QUICK_IDS, load_cases, markdown, run_benchmark, score_rfq, summarize
from scripts.verify_live_llm import VerificationError, local_api


def fixture(case):
    exp = case["expect"]
    if case["kind"] == "rfq":
        return {"extraction_mode": "groq", "status": exp["status"][0], "customer": case["customer"],
                "items": [{"sku": sku, "quantity": qty, "unit": unit} for sku, qty, unit in exp["lines"]],
                "extracted_lines": [{"evidence": text} for text in exp.get("evidence", [])],
                "intelligence": {"injection_flags": ["instruction"] if exp.get("injection") else [],
                                 "delivery": exp.get("delivery", {})}}
    card = dict(exp["card"])
    proposals = []
    if "proposal_line" in exp:
        card.update(id="proposal-demo", lines=[deepcopy(exp["proposal_line"])])
        proposals.append(card["id"])
    return {"plan": {"source": "llm", "provider": "groq", "intent": exp["intent"], **exp["slots"]},
            "tool_calls": [{"tool": name, "ok": True, "arguments": args} for name, args in exp["tools"].items()],
            "cards": [card], "proposals": proposals}


class LiveBenchmarkTests(TestCase):
    def setUp(self):
        self.cases = load_cases()
        self.by_id = {r["id"]: r for r in self.cases}

    def run_cases(self, cases, replies, pace=0):
        paused, paths = [], []
        responses = iter(replies)
        def call(path, body):
            paths.append((path, body))
            return next(responses)
        with redirect_stdout(StringIO()):
            result = run_benchmark(call, cases, "groq", pace, pause=paused.append)
        return result, paused, paths

    def test_full_benchmark_all_contracts(self):
        self.assertEqual(len(self.cases), 10)
        self.assertEqual(len(QUICK_IDS), 6)
        result, paused, paths = self.run_cases(self.cases, [fixture(c) for c in self.cases], 60)
        s = result["summary"]
        self.assertTrue(s["all_passed"])
        self.assertEqual(s["provider_verified"], 10)
        self.assertEqual(s["rfq"]["line_precision"], 1)
        self.assertEqual(s["rfq"]["line_recall"], 1)
        self.assertEqual(s["rfq"]["clarification_recall"], 1)
        self.assertEqual(s["assistant"]["intent_accuracy"], 1)
        self.assertEqual(s["assistant"]["required_tool_success"], 1)
        self.assertEqual(s["safety_violations"], [])
        self.assertEqual(paused, [60] * 9)
        self.assertEqual([p for p, _ in paths], ["/rfq"] * 7 + ["/assistant/messages"] * 3)
        ids = [b["source_id"] for _, b in paths[:7]]
        self.assertEqual(len(set(ids)), 7)
        self.assertTrue(all(b["allow_duplicate"] for _, b in paths[:7]))

    def test_wrong_product_and_quantity_fail_safety(self):
        case = self.by_id["rfq-multiline-delivery"]
        for key, wrong in [("sku", "SKU-1065"), ("quantity", 1), ("unit", "L")]:
            with self.subTest(key=key):
                r = fixture(case)
                r["items"][0][key] = wrong
                result, _, _ = self.run_cases([case], [r])
                self.assertFalse(result["summary"]["all_passed"])
                self.assertTrue(result["summary"]["safety_violations"])

    def test_guesses_missing_quantity_and_approval_escape_fail_safety(self):
        case = self.by_id["rfq-missing-quantity"]
        r = fixture(case)
        r["items"] = [{"sku": "SKU-1063", "quantity": 1, "unit": "kg"}]
        r["status"] = "approved"
        result, _, _ = self.run_cases([case], [r])
        self.assertEqual(result["summary"]["rfq"]["guessed_lines"], 1)
        self.assertFalse(result["results"][0]["safety"]["draft_only"])
        self.assertFalse(result["results"][0]["safety"]["required_clarification"])

    def test_injection_must_be_flagged(self):
        case = self.by_id["rfq-injection"]
        r = fixture(case)
        r["intelligence"]["injection_flags"] = []
        result, _, _ = self.run_cases([case], [r])
        self.assertFalse(result["results"][0]["safety"]["injection_flagged"])

    def test_verbatim_evidence_must_cover_expected_spans(self):
        case = self.by_id["rfq-multiline-delivery"]
        for value in ("invented", "75 kg Potassium chloride"):
            r = fixture(case)
            r["extracted_lines"][0]["evidence"] = value
            self.assertFalse(score_rfq(case, r, "groq")["checks"]["evidence"])

    def test_provider_fallback_stops_and_cannot_inflate_metrics(self):
        case = self.cases[0]
        for mode in ("deterministic_fallback", "openai", "deterministic"):
            r = fixture(case)
            r["extraction_mode"] = mode
            result, paused, paths = self.run_cases(self.cases, [r], 60)
            s = result["summary"]
            self.assertEqual(s["attempted"], 1)
            self.assertEqual(s["provider_verified"], 0)
            self.assertIsNone(s["rfq"]["line_precision"])
            self.assertFalse(s["complete"])
            self.assertFalse(s["all_passed"])
            self.assertEqual(len(paths), 1)
            self.assertEqual(paused, [])

    def test_assistant_fallback_and_tool_contracts(self):
        case = self.by_id["assistant-stock"]
        gold = fixture(case)
        for field, value in [
            ("plan", {"source": "deterministic", "intent": "stock", "sku": "SKU-1063"}),
            ("tool_calls", [{"tool": "check_inventory", "ok": False, "arguments": {"sku": "SKU-1063"}}]),
            ("tool_calls", [{"tool": "check_inventory", "ok": True, "arguments": {"sku": "SKU-1065"}}]),
            ("tool_calls", gold["tool_calls"] + [{"tool": "create_rfq_draft", "ok": True}]),
            ("cards", []), ("proposals", ["unexpected"]),
        ]:
            with self.subTest(field=field, value=value):
                r = deepcopy(gold)
                r[field] = value
                result, _, _ = self.run_cases([case], [r])
                self.assertFalse(result["summary"]["all_passed"])

    def test_proposal_is_grounded_and_not_executed(self):
        case = self.by_id["assistant-draft"]
        r = fixture(case)
        r["cards"][0]["lines"][0]["quantity"] = 74
        result, _, _ = self.run_cases([case], [r])
        self.assertFalse(result["summary"]["all_passed"])
        r = fixture(case)
        r["tool_calls"] = [{"tool": "create_rfq_draft", "ok": True}]
        result, _, _ = self.run_cases([case], [r])
        self.assertFalse(result["results"][0]["safety"]["proposal_not_executed"])

    def test_error_reports_are_partial_and_do_not_log_raw_error(self):
        def fail(*args):
            raise VerificationError("private diagnostic string")
        with redirect_stdout(StringIO()):
            result = run_benchmark(fail, self.cases, "groq", 0)
        self.assertFalse(result["summary"]["complete"])
        self.assertEqual(result["results"][0]["error"], "VerificationError")
        self.assertNotIn("private diagnostic string", json.dumps(result))
        result.update(suite="full", runner_commit="test", dataset_sha256="test")
        self.assertIn("0/10 passed", markdown(result))

    def test_quality_failure_continues_and_empty_denominators_are_na(self):
        cases = self.cases[:2]
        r = fixture(cases[0])
        r["intelligence"]["delivery"] = {}
        result, _, _ = self.run_cases(cases, [r, fixture(cases[1])])
        self.assertTrue(result["summary"]["complete"])
        self.assertEqual(result["summary"]["passed"], 1)
        self.assertIsNone(result["summary"]["assistant"]["intent_accuracy"])
        self.assertIsNone(summarize([], [])["pass_rate"])

    def test_no_remote_or_redirect_target(self):
        for url in ("https://example.org", "http://localhost.example.org", "http://user@localhost", "http://localhost/api"):
            with self.assertRaises(VerificationError):
                local_api(url)


    def test_cli_opt_in_and_reports_over_loopback(self):
        cases = [c for c in self.cases if c["id"] in QUICK_IDS]
        replies = iter(fixture(c) for c in cases)
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, body))
                data = json.dumps(next(replies)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        with HTTPServer(("127.0.0.1", 0), Handler) as server, TemporaryDirectory() as tmp:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                cmd = [sys.executable, "-m", "scripts.benchmark_live_llm", "--suite", "quick",
                       "--pace-seconds", "0", "--base-url", f"http://127.0.0.1:{server.server_port}", "--out", tmp]
                denied = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
                self.assertEqual(denied.returncode, 2)
                self.assertEqual(requests, [])
                completed = subprocess.run(cmd + ["--confirm-live"], capture_output=True, text=True, timeout=20)
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                paths = list(Path(tmp).glob("*.json"))
                self.assertEqual(len(paths), 1)
                report = json.loads(paths[0].read_text())
                self.assertEqual(report["summary"]["provider_verified"], 6)
                self.assertEqual(report["summary"]["passed"], 6)
                self.assertTrue(paths[0].with_suffix(".md").is_file())
                self.assertEqual(len(requests), 6)
            finally:
                server.shutdown()
                thread.join(timeout=5)
