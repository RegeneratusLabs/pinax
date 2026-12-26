import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pinax.grounding import GroundingIssue, validate_briefing, validate_field_report
from pinax.harness import (
    briefing_synthesis, chat_completion, field_synthesis, synthesise,
)


EVIDENCE = {
    "F:a:metric:accuracy": {"id": "F:a:metric:accuracy", "agent": "a", "type": "fact",
                            "text": "a accuracy latest 0.42 over 3 values", "values": [0.42, 3.0]},
    "F:b:metric:accuracy": {"id": "F:b:metric:accuracy", "agent": "b", "type": "fact",
                            "text": "b accuracy latest 0.71 over 2 values", "values": [0.71, 2.0]},
    "R:r1": {"id": "R:r1", "agent": "a", "type": "report", "text": "eval report", "values": [0.42]},
    "D:intake": {"id": "D:intake", "agent": None, "type": "derived", "text": "2 items", "values": [2.0]},
    "I:item-1": {"id": "I:item-1", "agent": None, "type": "item", "text": "pH 6.4", "values": [6.4]},
    "S:run-1": {"id": "S:run-1", "agent": "a", "type": "stage", "text": "stage result", "values": [6.4]},
}


def codes(errors):
    return [getattr(e, "code", None) for e in errors]


class GroundingCodeTests(unittest.TestCase):
    def test_schema_codes(self):
        kept, errors = validate_briefing([], EVIDENCE, {"a"})
        self.assertEqual(kept["summary"], None)
        self.assertEqual(codes(errors), ["schema"])
        parsed = {"summary": {"text": "No number.", "evidence": ["F:a:metric:accuracy"]},
                  "observations": "not a list", "feedback": []}
        _, errors = validate_briefing(parsed, EVIDENCE, {"a"})
        self.assertIn("schema", codes(errors))
        parsed = {"summary": {"text": "No number.", "evidence": ["F:a:metric:accuracy"]},
                  "observations": [{"text": "ok", "evidence": ["F:a:metric:accuracy"]}],
                  "feedback": [{"agent": "a", "text": "ok", "evidence": ["F:a:metric:accuracy"],
                                "confidence": "medium"}, "not-an-object"]}
        _, errors = validate_briefing(parsed, EVIDENCE, {"a"})
        self.assertIn("schema", codes(errors))

    def test_citation_and_unknown_evidence_codes(self):
        parsed = {"summary": {"text": "No number.", "evidence": []},
                  "observations": [{"text": "No evidence.", "evidence": ["F:nope"]},
                                   {"text": "Bad type.", "evidence": [3]},
                                   {"text": "Too many.", "evidence": [f"F:x{i}" for i in range(13)]}],
                  "feedback": []}
        _, errors = validate_briefing(parsed, EVIDENCE, {"a"})
        self.assertEqual(codes(errors).count("citations"), 3)
        self.assertIn("unknown_evidence", codes(errors))

    def test_agent_ownership_and_confidence_codes(self):
        parsed = {"summary": {"text": "No number.", "evidence": ["F:a:metric:accuracy"]},
                  "observations": [],
                  "feedback": [
                      {"agent": "a", "text": "Use b evidence.", "confidence": "medium",
                       "evidence": ["F:b:metric:accuracy"]},
                      {"agent": "ghost", "text": "Unknown agent.", "confidence": "medium",
                       "evidence": ["F:a:metric:accuracy"]},
                      {"agent": "a", "text": "Bad confidence.", "confidence": "very-high",
                       "evidence": ["F:a:metric:accuracy"]},
                  ]}
        kept, errors = validate_briefing(parsed, EVIDENCE, {"a"})
        self.assertEqual(kept["feedback"], [])
        self.assertEqual(codes(errors).count("agent_ownership"), 2)
        self.assertEqual(codes(errors).count("confidence"), 1)
        self.assertTrue(any("must cite evidence for agent" in str(e) for e in errors))

    def test_numeric_and_block_limit_codes(self):
        parsed = {"summary": {"text": "Accuracy is 99%.", "evidence": ["F:a:metric:accuracy"]},
                  "observations": [{"text": "ok " + "x" * 700, "evidence": ["F:a:metric:accuracy"]}],
                  "feedback": []}
        _, errors = validate_briefing(parsed, EVIDENCE, {"a"})
        self.assertIn("numeric", codes(errors))
        self.assertIn("block_limit", codes(errors))
        parsed = {"summary": {"text": "No number.", "evidence": ["F:a:metric:accuracy"]},
                  "observations": [{"text": "ok", "evidence": ["F:a:metric:accuracy"]}] * 13,
                  "feedback": []}
        _, errors = validate_briefing(parsed, EVIDENCE, {"a"})
        self.assertIn("block_limit", codes(errors))

    def test_field_codes_and_action_citation_rule(self):
        bad = {
            "summary": {"text": "Two items.", "evidence": ["D:intake"]},
            "findings": [{"title": "Finding", "text": "Accuracy 99%.", "confidence": "high",
                          "evidence": ["F:a:metric:accuracy"]}],
            "actions": [{"text": "Do nothing.", "evidence": ["D:intake"]}],
            "open_questions": [{"text": "Unknown.", "evidence": ["F:nope"]}],
        }
        kept, errors = validate_field_report(bad, EVIDENCE)
        self.assertEqual(kept["findings"], [])
        self.assertEqual(kept["actions"], [])
        self.assertEqual(kept["open_questions"], [])
        self.assertIn("numeric", codes(errors))
        self.assertIn("citations", codes(errors))
        self.assertIn("unknown_evidence", codes(errors))
        self.assertTrue(any("item or stage evidence" in str(e) for e in errors))
        good = {
            "summary": {"text": "Two items.", "evidence": ["D:intake"]},
            "findings": [{"title": "Finding", "text": "Accuracy 42%.", "confidence": "high",
                          "evidence": ["F:a:metric:accuracy"]}],
            "actions": [{"text": "Retest pH.", "evidence": ["I:item-1"]}],
            "open_questions": [],
        }
        kept, errors = validate_field_report(good, EVIDENCE)
        self.assertEqual(errors, [])
        self.assertEqual(kept["actions"][0]["evidence"], ["I:item-1"])

    def test_issue_is_still_a_human_readable_string(self):
        _, errors = validate_briefing("not json", EVIDENCE, {"a"})
        issue = errors[0]
        self.assertIsInstance(issue, GroundingIssue)
        self.assertIsInstance(issue, str)
        self.assertEqual(issue.code, "schema")
        self.assertIn("JSON object", issue)
        self.assertEqual(issue[:3], "out")


class SynthesisValidationTests(unittest.TestCase):
    def test_retry_then_success_reports_bounded_stats_without_raw_text(self):
        good = json.dumps({"summary": {"text": "Accuracy is 42%.", "evidence": ["F:a:metric:accuracy"]},
                           "observations": [], "feedback": []})
        bad = json.dumps({"summary": {"text": "Accuracy is 99%.", "evidence": ["F:a:metric:accuracy"]},
                          "observations": [], "feedback": []})
        calls = []
        def call(messages):
            calls.append(messages)
            return bad if len(calls) == 1 else good
        result = synthesise(call, "briefing", EVIDENCE, {}, {"a"})
        self.assertEqual(result["status"], "synthesised")
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(len(calls), 2)
        stats = result["validation"]
        self.assertEqual(stats["final_status"], "synthesised")
        self.assertEqual(stats["attempts"], 2)
        self.assertEqual(len(stats["attempt_details"]), 2)
        self.assertEqual(stats["attempt_details"][0]["dropped"]["numeric"], 1)
        self.assertEqual(stats["attempt_details"][0]["status"], "failed")
        self.assertEqual(stats["dropped_by_code"], {"numeric": 1})
        self.assertEqual(stats["kept_blocks"]["summary"], 1)
        blob = json.dumps(stats)
        self.assertNotIn("99", blob)
        self.assertNotIn("Accuracy is", blob)
        self.assertIn("numeric", stats["issue_codes"])

    def test_final_failure_is_facts_only_with_two_attempt_stats(self):
        bad = json.dumps({"summary": {"text": "Accuracy is 99%.", "evidence": ["F:a:metric:accuracy"]},
                          "observations": [], "feedback": []})
        result = synthesise(lambda messages: bad, "briefing", EVIDENCE, {}, {"a"})
        self.assertEqual(result["status"], "facts-only")
        stats = result["validation"]
        self.assertEqual(stats["final_status"], "facts-only")
        self.assertEqual(stats["dropped_by_code"], {"numeric": 2})
        self.assertEqual(sum(stats["kept_blocks"].values()), 0)
        self.assertEqual([a["attempt"] for a in stats["attempt_details"]], [1, 2])

    def test_partial_keeps_valid_blocks_and_counts_drops(self):
        partial = json.dumps({
            "summary": {"text": "Accuracy is 42%.", "evidence": ["F:a:metric:accuracy"]},
            "observations": [{"text": "Not supported 99%.", "evidence": ["F:a:metric:accuracy"]}],
            "feedback": [],
        })
        result = synthesise(lambda messages: partial, "briefing", EVIDENCE, {}, {"a"})
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["blocks"]["summary"]["text"], "Accuracy is 42%.")
        self.assertEqual(result["validation"]["kept_blocks"]["summary"], 1)
        self.assertEqual(result["validation"]["dropped_by_code"].get("numeric"), 2)

    def test_synthesis_metadata_is_optional_and_persisted_when_given(self):
        blocks = {"summary": None, "observations": [], "feedback": []}
        plain = briefing_synthesis(blocks, model_name="M", model_id="m", status="facts-only")
        self.assertNotIn("validation", plain)
        self.assertNotIn("usage", plain)
        self.assertNotIn("latency_s", plain)
        validation = {"final_status": "facts-only", "attempts": []}
        usage = {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}
        full = briefing_synthesis(blocks, model_name="M", model_id="m", status="facts-only",
                                  validation=validation, usage=usage, latency_s=1.25)
        self.assertEqual(full["validation"], validation)
        self.assertEqual(full["usage"], usage)
        self.assertEqual(full["latency_s"], 1.25)
        field = field_synthesis({"summary": None}, model_name="M", model_id="m",
                                status="facts-only", validation=validation, usage=usage)
        self.assertEqual(field["usage"], usage)


class _ModelHandler(BaseHTTPRequestHandler):
    response = None
    requests = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).requests.append(body)
        data = json.dumps(type(self).response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class CompletionMetadataTests(unittest.TestCase):
    def _serve(self, response):
        handler = type("H", (_ModelHandler,), {"response": response, "requests": []})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return server.server_address[1], handler

    def test_usage_and_latency_are_sunk_when_reported(self):
        port, handler = self._serve({
            "model": "ServedModel",
            "choices": [{"message": {"content": "{\"ok\": true}"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
        })
        meta = {}
        seen = []
        text = chat_completion(f"http://127.0.0.1:{port}/v1", "ServedModel",
                               [{"role": "user", "content": "hi"}],
                               metadata=meta, on_metadata=seen.append)
        self.assertEqual(text, "{\"ok\": true}")
        self.assertEqual(meta["usage"], {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17})
        self.assertGreaterEqual(meta["latency_s"], 0)
        self.assertEqual(meta["response_model"], "ServedModel")
        self.assertEqual(seen[0]["usage"], meta["usage"])
        # default callers still work
        self.assertEqual(chat_completion(f"http://127.0.0.1:{port}/v1", "ServedModel",
                                         [{"role": "user", "content": "hi"}]), "{\"ok\": true}")
        self.assertEqual(handler.requests[0]["model"], "ServedModel")

    def test_no_usage_reported_means_no_usage_key(self):
        port, _ = self._serve({"choices": [{"message": {"content": "plain"}}]})
        meta = {}
        chat_completion(f"http://127.0.0.1:{port}/v1", "m",
                        [{"role": "user", "content": "hi"}], metadata=meta)
        self.assertNotIn("usage", meta)
        self.assertIn("latency_s", meta)


if __name__ == "__main__":
    unittest.main()
