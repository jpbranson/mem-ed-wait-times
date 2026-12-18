import importlib.util
import json
import os
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from edwait.data import registry, timestamp
from edwait.latest import build_latest, publish_latest
from tests.fakes import MemoryS3, attempt, record

spec = importlib.util.spec_from_file_location("collector", "mem-ed-lambda.py")
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


def reply(body, status=200):
    response = requests.Response()
    response.status_code, response._content = status, body
    response.elapsed = timedelta(milliseconds=200)
    return response


def source(**get):
    """Patch the collector's HTTP session; get takes return_value or side_effect."""
    session = patch.object(collector.requests, "Session")
    session.start().return_value.__enter__.return_value.get.configure_mock(**get)
    return session


class LatestTests(unittest.TestCase):
    def setUp(self):
        self.facilities = [f for f in registry() if f["slug"] in ("memphis", "desoto")]
        self.generated = "2026-09-14T01:00:00Z"

    def build(self, previous=None, rows=None, attempts=None):
        return build_latest(previous, rows or [], attempts or {}, self.facilities, generated_at=self.generated)

    def test_partial_failure_retains_success_and_separate_attempt(self):
        before = self.build(rows=[record()], attempts={"memphis": attempt()})
        after = self.build(before, attempts={"memphis": attempt("2026-09-14T00:15:00Z", "failed"), "desoto": attempt(state="failed")})
        item = next(f for f in after["facilities"] if f["slug"] == "memphis")
        self.assertEqual(item["last_success"], record())
        self.assertEqual(item["reporting_state"], "failed")
        self.assertEqual(after["coverage"]["failed_latest_attempt"], 2)
        self.assertEqual(after["coverage"]["missing"], 1)

    def test_old_batch_does_not_roll_back_new_success_or_failure(self):
        newer = record(wait=50, batch="2026-09-14T00:15:00Z", observed="2026-09-14T00:16:00Z")
        previous = self.build(rows=[newer], attempts={"memphis": attempt("2026-09-14T00:30:00Z", "failed")})
        after = self.build(previous, [record()], {"memphis": attempt()})
        self.assertEqual(after["facilities"][0]["last_success"], newer)
        self.assertEqual(after["facilities"][0]["reporting_state"], "failed")

    def test_equal_zero_is_success_not_feed_failure_and_other_metric_is_excluded(self):
        after = self.build(rows=[record(wait=0), record(wait=123, metric="OTHER")], attempts={"memphis": attempt()})
        self.assertEqual(after["facilities"][0]["last_success"]["wait_minutes"], 0)
        self.assertEqual(after["facilities"][0]["reporting_state"], "reporting")

    def test_health_counts_facilities_the_dashboard_labels_recently_collected(self):
        rows = [record(), record("desoto", observed="2026-09-14T00:00:09+00:00")]

        def health(generated, desoto="success"):
            attempts = {"memphis": attempt(), "desoto": attempt(state=desoto)}
            return build_latest(None, rows, attempts, self.facilities, generated_at=generated)["health"]

        self.assertEqual(health("2026-09-14T00:10:00Z"), {"status": "ok", "last_success_at": "2026-09-14T00:00:09+00:00",
                                                          "expect_every": "15m", "detail": "2/2 facilities current"})
        partial = health("2026-09-14T00:10:00Z", desoto="failed")
        self.assertEqual((partial["status"], partial["detail"]), ("warn", "1/2 facilities current; 1 failed the latest collection"))
        self.assertEqual(health("2026-09-14T00:30:09Z")["status"], "fail")  # desoto is exactly 1800 s old: stale
        never = self.build()["health"]
        self.assertEqual((never["status"], never["last_success_at"]), ("fail", None))

    def test_conditional_publication_retry_cache_and_failed_write_retention(self):
        s3 = MemoryS3()
        s3.conflict_once = True
        publish_latest(s3, "web", [record()], {"memphis": attempt()}, self.facilities)
        before = s3.objects["web", "data/latest.json"]["Body"]
        self.assertIn("no-store", s3.objects["web", "data/latest.json"]["CacheControl"])
        s3.fail_put = "latest.json"
        with self.assertRaises(Exception):
            publish_latest(s3, "web", [], {"memphis": attempt(state="failed")}, self.facilities)
        self.assertEqual(s3.objects["web", "data/latest.json"]["Body"], before)

    def test_corrupt_previous_artifact_is_not_treated_as_absent(self):
        s3 = MemoryS3()
        s3.put_object(Bucket="web", Key="data/latest.json", Body=b"corrupt")
        with self.assertRaises(ValueError):
            publish_latest(s3, "web", [record()], {}, self.facilities)
        self.assertEqual(s3.objects["web", "data/latest.json"]["Body"], b"corrupt")

    def test_all_failed_collection_publishes_attempts_before_raising(self):
        s3 = MemoryS3()
        attempts = {f: attempt(state="failed") for f in collector.FACILITIES}
        with patch.object(collector.boto3, "client", return_value=s3), patch.object(collector, "collect", return_value=([], attempts)), patch.dict(os.environ, {"BUCKET": "raw", "LATEST_BUCKET": "web"}):
            with self.assertRaisesRegex(RuntimeError, "failure artifact published"):
                collector.lambda_handler({}, None)
        self.assertEqual(s3.json("web", "data/latest.json")["coverage"]["failed_latest_attempt"], 20)
        self.assertEqual(s3.json("web", "data/latest.json")["health"]["status"], "fail")
        self.assertTrue(any(k.startswith("operations/collection/") for b, k in s3.objects))
        self.assertFalse(any(k.startswith("raw/") for b, k in s3.objects))

    def test_collector_deadline_records_unattempted_facilities(self):
        context = Mock()
        context.get_remaining_time_in_millis.return_value = 20000
        with patch.object(collector, "fetch_facility") as fetch:
            records, attempts = collector.collect(timestamp("2026-09-14T00:00:00Z"), context)
        fetch.assert_not_called()
        self.assertEqual(records, [])
        self.assertEqual(len(attempts), 20)
        self.assertEqual({a["error_code"] for a in attempts.values()}, {"collection_deadline"})

    def test_successful_handler_preserves_raw_then_publishes_operations_and_latest(self):
        s3 = MemoryS3()
        attempts = {f: attempt(state="failed") for f in collector.FACILITIES}
        attempts["memphis"] = attempt()
        with patch.object(collector.boto3, "client", return_value=s3), patch.object(collector, "collect", return_value=([record()], attempts)), patch.dict(os.environ, {"BUCKET": "raw", "LATEST_BUCKET": "web"}):
            result = collector.lambda_handler({}, None)
        self.assertEqual(result["records"], 1)
        keys = list(s3.objects)
        self.assertTrue(keys[0][1].startswith("raw/ed_wait/"))
        self.assertEqual(json.loads(s3.objects[keys[0]]["Body"]), record())
        self.assertTrue(keys[1][1].startswith("operations/collection/"))
        self.assertEqual(keys[2], ("web", "data/latest.json"))
        self.assertEqual(s3.json("web", "data/latest.json")["coverage"]["failed_latest_attempt"], 19)

    def test_expected_metric_absence_and_request_failure_are_separate(self):
        with patch.object(collector, "FACILITIES", ["memphis", "desoto"]), patch.object(collector.time, "sleep"), patch.object(collector, "fetch_facility", side_effect=[[record(metric="OTHER")], requests.Timeout()]):
            records, attempts = collector.collect(timestamp("2026-09-13T23:59:00Z"))
        self.assertEqual(len(records), 1)
        self.assertEqual(attempts["memphis"]["error_code"], "expected_metric_missing")
        self.assertEqual(attempts["desoto"]["error_code"], "request_failed")

    def test_upstream_validation_does_not_truncate_decimals_or_accept_empty(self):
        session = Mock()
        response = session.get.return_value
        response.elapsed.total_seconds.return_value = 0.2
        for bad in ({}, [], {"CV_ED_Wait": 1.5}, {"CV_ED_Wait": True}, {"CV_ED_Wait": None}):
            response.json.return_value = bad
            with self.assertRaises(ValueError):
                collector.fetch_facility(session, "memphis", "2026-09-13T00:00:00Z")
        response.json.return_value = {"CV_ED_Wait": "0"}
        self.assertEqual(collector.fetch_facility(session, "memphis", "2026-09-13T00:00:00Z")[0]["wait_minutes"], 0)

    def test_failed_fetches_record_which_check_failed_and_the_http_status(self):
        cases = [(reply(b"", 503), ("request_failed", "http_error", 503)),
                 (requests.ReadTimeout(), ("request_failed", "timeout", None)),
                 (requests.ConnectionError(), ("request_failed", "connection_error", None)),
                 (reply(b"<html>Service Unavailable</html>"), ("request_failed", "invalid JSON", 200)),
                 (reply(b"{}"), ("invalid_response", "empty object", 200)),
                 (reply(b"[]"), ("invalid_response", "not an object (array)", 200)),
                 (reply(b"null"), ("invalid_response", "not an object (null)", 200)),
                 (reply(b'{"CV_ED_Wait": null}'), ("invalid_response", "non-integer metric (null)", 200)),
                 (reply(b'{"CV_ED_Wait": ""}'), ("invalid_response", "non-integer metric (empty string)", 200)),
                 (reply(b'{"CV_ED_Wait": "N/A"}'), ("invalid_response", "non-integer metric (string)", 200)),
                 (reply(b'{"CV_ED_Wait": 1.5}'), ("invalid_response", "non-integer metric (number)", 200)),
                 (reply(b'{"CV_ED_Wait": "30"}'), (None, None, None))]
        slugs = collector.FACILITIES[:len(cases)]
        session = source(side_effect=[c[0] for c in cases])
        self.addCleanup(session.stop)
        with patch.object(collector, "FACILITIES", slugs), patch.object(collector.time, "sleep"), \
             self.assertLogs(level="WARNING") as logs:
            records, attempts = collector.collect(timestamp("2026-09-13T23:59:00Z"))
        for slug, (_, expected) in zip(slugs, cases):
            with self.subTest(expected=expected):
                attempt = attempts[slug]
                self.assertEqual((attempt["error_code"], attempt["error_detail"], attempt["http_status"]), expected)
                self.assertEqual(attempt["state"], "failed" if expected[0] else "success")
        self.assertEqual([r["wait_minutes"] for r in records], [30])
        self.assertEqual(len(logs.output), len(cases) - 1)
        self.assertIn(f"facility_collection_failed facility={slugs[0]} code=request_failed "
                      "detail=http_error http_status=503", logs.output[0])
        stored = json.dumps(attempts) + "".join(logs.output)
        self.assertNotIn("Service Unavailable", stored)
        self.assertNotIn("N/A", stored)

    def test_diagnosis_needs_no_response_and_never_stores_exception_text(self):
        for error, expected in [(requests.HTTPError(), ("request_failed", "http_error", None)),
                                (requests.TooManyRedirects(), ("request_failed", "request_error", None)),
                                (ValueError("observation predates batch: source text"), ("invalid_response", "invalid value", None)),
                                (TypeError("source text"), ("invalid_response", "unexpected value type", None))]:
            with self.subTest(error=type(error).__name__):
                self.assertEqual(tuple(collector.diagnose(error).values()), expected)

    def test_every_facility_empty_keeps_diagnostics_out_of_the_public_artifact(self):
        # The 2026-12-18 02:23 UTC outage shape: HTTP 200 with a body that fails the checks, for all 20.
        s3 = MemoryS3()
        session = source(return_value=reply(b"{}"))
        self.addCleanup(session.stop)
        with patch.object(collector.boto3, "client", return_value=s3), patch.object(collector.time, "sleep"), \
             patch.dict(os.environ, {"BUCKET": "raw", "LATEST_BUCKET": "web"}):
            with self.assertRaisesRegex(RuntimeError, "failure artifact published"):
                collector.lambda_handler({}, None)
        summary = next(json.loads(v["Body"]) for (b, k), v in s3.objects.items() if k.startswith("operations/collection/"))
        self.assertEqual(len(summary["attempts"]), 20)
        for attempt in summary["attempts"].values():
            self.assertEqual((attempt["error_code"], attempt["error_detail"], attempt["http_status"]),
                             ("invalid_response", "empty object", 200))
        latest = s3.json("web", "data/latest.json")
        raw = json.loads(Path("docs/ed-wait.schema.json").read_text())
        schema = json.loads(Path("docs/latest.schema.json").read_text())
        Draft202012Validator(schema, registry=Registry().with_resource(raw["$id"], Resource.from_contents(raw)),
                             format_checker=FormatChecker()).validate(latest)
        for facility in latest["facilities"]:
            self.assertEqual(set(facility["last_attempt"]), set(collector.PUBLIC_ATTEMPT_FIELDS))
            self.assertEqual(facility["last_attempt"]["error_code"], "invalid_response")


if __name__ == "__main__":
    unittest.main()
