import copy
import itertools
import json
import logging
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from jsonschema import Draft202012Validator, FormatChecker

from edwait import regional_collector as collector
from tests.fakes import MemoryS3


FIXTURES = Path(__file__).parent / "fixtures" / "regional"
BATCH = "2026-09-27T14:42:00+00:00"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class RegionalCollectorTests(unittest.TestCase):
    def setUp(self):
        self.methodist = fixture("methodist.json")
        self.start = collector.aware(BATCH)
        self.end = self.start + timedelta(days=1)
        self.forrest = (FIXTURES / "forrest.html").read_text(encoding="utf-8")
        self.widget_html = (FIXTURES / "methodist-widget.html").read_text(encoding="utf-8")

    def methodist_record(self):
        return collector.parse_methodist(self.methodist, "methodist-university", BATCH)

    def university(self):
        return next(d for d in self.methodist["OnMyWayDepartments"]
                    if d["Name"] == collector.METHODIST["methodist-university"])

    def widget(self, html=None):
        session = Mock()
        session.request.return_value = Mock(text=self.widget_html if html is None else html)
        return collector.methodist_widget(session), session

    def average_record(self, html=None):
        return collector.parse_methodist_average(self.widget(html)[0], "methodist-university", BATCH)

    def saint_francis_row(self, times):
        session = Mock()
        responses = [Mock(), Mock()]
        for response, payload in zip(responses, [fixture("saint-francis-hospital-schedules.json"), times]):
            response.json.return_value = payload
        session.request.side_effect = responses
        with patch.object(collector, "utcnow", return_value=self.start):
            return collector.fetch_saint_francis(session, "ephemeral", "saint-francis-memphis", BATCH), session

    def test_live_methodist_fixture_preserves_ranges_and_excludes_urgent_care(self):
        expected = [(5, 20), (55, 115), (60, 105), (10, 25), (15, 30)]
        for slug, bounds in zip(collector.METHODIST, expected):
            record = collector.parse_methodist(self.methodist, slug, BATCH)
            self.assertEqual(record["status"], "available")
            self.assertEqual((record["value"]["lower_minutes"], record["value"]["upper_minutes"]), bounds)
            self.assertNotIn("wait_minutes", record)
        self.university()["IsEDDep"] = False
        with self.assertRaises(ValueError):
            self.methodist_record()

    def test_methodist_hidden_null_negative_decimal_bool_and_reversed_bounds(self):
        for fields, status in [({"CanShowWaitInfo": False}, "unavailable"),
                               ({"WaitTime": None}, "unavailable"),
                               ({"WaitTime": -1}, "invalid"), ({"WaitTime": True}, "invalid"),
                               ({"WaitTime": 2.5}, "invalid"), ({"WaitTimeLower": 21}, "invalid"),
                               ({"MaxValueHit": "false"}, "invalid")]:
            with self.subTest(fields=fields):
                self.methodist = fixture("methodist.json")
                self.university().update(fields)
                record = self.methodist_record()
                self.assertEqual(record["status"], status)
                self.assertIsNone(record["value"])

    def test_methodist_zero_single_and_capped_bound(self):
        self.university().update(WaitTime=0, WaitTimeLower=None)
        self.assertEqual(self.methodist_record()["value"],
                         {"lower_minutes": 0, "upper_minutes": 0, "lower_bound_only": False})
        self.university().update(WaitTime=120, MaxValueHit=True)
        self.assertEqual(self.methodist_record()["value"],
                         {"lower_minutes": 120, "upper_minutes": None, "lower_bound_only": True})
        # Match the site's formatter: distinct bounds remain a range.
        self.university()["WaitTimeLower"] = 60
        self.assertEqual(self.methodist_record()["value"]["upper_minutes"], 120)

    def test_methodist_missing_duplicate_and_bad_department_are_rejected(self):
        self.methodist["OnMyWayDepartments"].append(copy.deepcopy(self.university()))
        with self.assertRaises(ValueError):
            self.methodist_record()
        for payload in ({}, {"OnMyWayDepartments": []}, {"OnMyWayDepartments": [None]}):
            with self.assertRaises((ValueError, KeyError)):
                collector.parse_methodist(payload, "methodist-university", BATCH)

    def test_missing_contract_fields_and_nonfinite_json_fail_clearly(self):
        del self.university()["CanShowWaitInfo"]
        with self.assertRaises(ValueError):
            self.methodist_record()
        response = requests.Response()
        response._content = b'{"WaitTime": NaN}'
        with self.assertRaises(ValueError):
            collector.json_body(response)
        schedules = fixture("saint-francis-hospital-schedules.json")
        schedules["meta"] = None
        with self.assertRaises(ValueError):
            collector.select_schedules(schedules, "953125689", "saint-francis-hospital")

    def test_one_changed_methodist_department_does_not_drop_other_hospitals(self):
        self.university()["CanShowWaitInfo"] = None
        with patch.object(collector, "methodist_payload", return_value=self.methodist), \
             patch.object(collector, "methodist_widget", return_value=self.widget()[0]), \
             patch.object(collector, "inquicker_token", side_effect=requests.Timeout()), \
             patch.object(collector, "request", side_effect=requests.HTTPError()):
            records, summary = collector.collect(self.start)
        self.assertEqual(len(records), 9)
        self.assertEqual((summary["success"], summary["partial"]), (4, 1))
        attempt = summary["attempts"]["methodist-university"]
        self.assertEqual((attempt["state"], attempt["error_code"]), ("partial", "invalid_response"))
        self.assertEqual(attempt["collected_metrics"], ["average_wait"])

    def test_methodist_bootstrap_uses_fresh_session_token_and_read_only_post(self):
        session = Mock()
        page = Mock(text='<input value="fresh-token" name="__RequestVerificationToken">'
                    '<script>{"WorkflowSettings":{},"ReasonsForVisit":[{"Title":"Urgent Visit","Id":"fresh-id"}]}</script>')
        response = Mock()
        response.json.return_value = self.methodist
        session.request.side_effect = [page, response]
        self.assertEqual(collector.methodist_payload(session), self.methodist)
        call = session.request.call_args
        self.assertEqual(call.args, ("POST", collector.METHODIST_API))
        self.assertEqual(call.kwargs["data"]["__RequestVerificationToken"], "fresh-token")
        self.assertEqual(call.kwargs["data"]["rfvId"], "fresh-id")
        self.assertEqual(call.kwargs["timeout"], (3, 10))

    def test_methodist_widget_reads_the_five_published_departments_in_one_get(self):
        widget, session = self.widget()
        self.assertEqual(session.request.call_args.args, ("GET", collector.METHODIST_WIDGET))
        self.assertEqual(session.request.call_args.kwargs, {"timeout": (3, 10)})
        expected = [85, 32, 24, 74, 37]
        for slug, minutes in zip(collector.METHODIST, expected):
            record = collector.parse_methodist_average(widget, slug, BATCH)
            self.assertEqual((record["metric"], record["status"]), ("average_wait", "available"))
            self.assertEqual(record["value"], {"minutes": minutes})
            self.assertEqual(record["source_url"], collector.METHODIST_CARE_URL)
            self.assertEqual(record["source_endpoint"], collector.METHODIST_WIDGET)
        self.assertEqual(self.average_record()["source_value"],
                         {"name": "Methodist University Emergency Department",
                          "wait_text": "1 hr 25 min", "timebracket": "5"})

    def test_methodist_average_keeps_zero_and_hours_and_rejects_other_wording(self):
        shown = '<span class="waitTimeNumber">1</span><span class="waitTimeUnit"> hr</span> ' \
                '<span class="waitTimeNumber">25</span><span class="waitTimeUnit"> min</span>'
        self.assertEqual(self.widget_html.count(shown), 1)
        for text, minutes in [("0 min", 0), ("2 hr", 120), ("10 hr 5 min", 605)]:
            with self.subTest(text=text):
                self.assertEqual(self.average_record(self.widget_html.replace(shown, text))["value"],
                                 {"minutes": minutes})
        for text in ("", "Closed", "-5 min", "4+ hr", "1.5 hr", "25 mins", "25 min or more", "x" * 500):
            with self.subTest(text=text):
                record = self.average_record(self.widget_html.replace(shown, text))
                self.assertEqual((record["status"], record["reason"], record["value"]),
                                 ("invalid", "unrecognized_wait_text", None))
                self.assertEqual(record["source_value"]["wait_text"], text[:collector.WIDGET_CHARS])
        # A row without the wait section or its bracket is still evidence, not a wait.
        record = self.average_record(self.widget_html.replace('class="waitTimeSection" data-timebracket="5"', ""))
        self.assertEqual((record["status"], record["source_value"]["wait_text"],
                          record["source_value"]["timebracket"]), ("invalid", "", None))

    def test_methodist_widget_rejects_missing_extra_and_duplicate_departments(self):
        start = self.widget_html.index('<li class="depAndTime">')
        row = self.widget_html[start:self.widget_html.index("</li>", start) + len("</li>")]
        self.assertIn("Methodist University Emergency Department", row)
        # With no valid department ID the widget lists every department, including these.
        extra = row.replace("Methodist University Emergency Department", "LeBonheur Children&#39;s Emergency")
        script = '<script>document.write("' + row.replace('"', '\\"').replace("\n", " ") + '")</script>'
        cases = {"missing": self.widget_html.replace(row, ""), "duplicate": self.widget_html.replace(row, row + row),
                 "extra": self.widget_html.replace(row, row + extra),
                 "renamed": self.widget_html.replace("Methodist North Emergency", "Methodist North Minor Medical Center"),
                 "only in a script": self.widget_html.replace(row, script),
                 "another page": self.forrest, "refusal": "<h1>Access denied</h1>"}
        for case, html in cases.items():
            with self.subTest(case=case):
                with self.assertRaises(collector.SourceError) as caught:
                    self.widget(html)
                self.assertEqual(str(caught.exception), "unexpected ER widget departments")

    def test_methodist_sources_fail_independently_and_the_facility_is_partial(self):
        blocked = requests.HTTPError(response=Mock(status_code=403))
        for payload, widget, metric, error in [
                ({"return_value": self.methodist}, {"side_effect": blocked}, "estimated_wait_range",
                 ("request_failed", "http_error", 403)),
                ({"side_effect": requests.Timeout()}, {"return_value": self.widget()[0]}, "average_wait",
                 ("request_failed", "timeout", None))]:
            with self.subTest(kept=metric), \
                 patch.object(collector, "methodist_payload", **payload), \
                 patch.object(collector, "methodist_widget", **widget), \
                 patch.object(collector, "inquicker_token", side_effect=requests.Timeout()), \
                 patch.object(collector, "request", side_effect=requests.HTTPError()):
                records, summary = collector.collect(self.start)
                self.assertEqual([(r["metric"], r["status"]) for r in records], [(metric, "available")] * 5)
                self.assertEqual((summary["success"], summary["partial"], summary["failed"]), (0, 5, 3))
                for facility in collector.METHODIST:
                    attempt = summary["attempts"][facility]
                    self.assertEqual((attempt["state"], attempt["collected_metrics"]), ("partial", [metric]))
                    self.assertEqual(attempt["expected_metrics"], ["estimated_wait_range", "average_wait"])
                    self.assertEqual((attempt["error_code"], attempt["error_detail"], attempt["http_status"]), error)

    def test_methodist_invalid_average_is_partial_and_both_failed_sources_fail_the_facility(self):
        html = self.widget_html.replace('<span class="waitTimeNumber">24</span>', "Closed")
        with patch.object(collector, "methodist_payload", return_value=self.methodist), \
             patch.object(collector, "methodist_widget", return_value=self.widget(html)[0]), \
             patch.object(collector, "inquicker_token", side_effect=requests.Timeout()), \
             patch.object(collector, "request", side_effect=requests.HTTPError()):
            records, summary = collector.collect(self.start)
        attempt = summary["attempts"]["methodist-south"]
        self.assertEqual((attempt["state"], attempt["error_code"], attempt["error_detail"], attempt["http_status"]),
                         ("partial", "invalid_source_value", "unrecognized_wait_text", None))
        self.assertEqual(attempt["collected_metrics"], ["estimated_wait_range", "average_wait"])
        self.assertEqual((len(records), summary["success"], summary["partial"]), (10, 4, 1))
        # The first failed source is the one recorded.
        with patch.object(collector, "methodist_payload", side_effect=requests.Timeout()), \
             patch.object(collector, "methodist_widget", side_effect=collector.SourceError("unexpected ER widget departments")), \
             patch.object(collector, "inquicker_token", side_effect=requests.Timeout()), \
             patch.object(collector, "request", side_effect=requests.HTTPError()):
            records, summary = collector.collect(self.start)
        attempt = summary["attempts"]["methodist-south"]
        self.assertEqual((records, summary["failed"]), ([], 8))
        self.assertEqual((attempt["state"], attempt["error_detail"], attempt["collected_metrics"]),
                         ("failed", "timeout", []))

    def test_inquicker_fixtures_match_facility_and_emergency_service(self):
        for name, facility, schedule in [("saint-francis-hospital", "953125689", "17"),
                                         ("saint-francis-hospital-bartlett", "953125690", "18")]:
            schedules = fixture(name + "-schedules.json")
            self.assertEqual(collector.select_schedules(schedules, facility, name), [schedule])
            slots = collector.parse_slots(fixture(name + "-times.json"), [schedule], self.start, self.end)
            self.assertEqual(slots["next_available_at"], "2026-09-27T15:30:00+00:00")
            self.assertTrue(slots["available_slots"])
            self.assertEqual(slots["timezone"], "America/Chicago")
            with self.assertRaises(ValueError):
                collector.select_schedules(schedules, "wrong-facility", name)
            # The included facility must be this hospital's ER, or the run fails.
            for change in ({"permalink": "another-hospital"}, {"facility-type": "Urgentcare"}):
                bad = copy.deepcopy(schedules)
                bad["included"][0]["attributes"].update(change)
                with self.subTest(change=change), self.assertRaises(ValueError):
                    collector.select_schedules(bad, facility, name)
            del schedules["included"]
            with self.assertRaises(ValueError):
                collector.select_schedules(schedules, facility, name)
            schedules = fixture(name + "-schedules.json")
            schedules["meta"]["record-count"] = 2
            with self.assertRaises(ValueError):
                collector.select_schedules(schedules, facility, name)

    def test_inquicker_no_slots_is_explicit_and_next_time_can_be_outside_window(self):
        payload = [{"schedule-id": "17", "appointment-type-id": "", "times": [], "next-time": None}]
        empty = collector.parse_slots(payload, ["17"], self.start, self.end)
        self.assertIsNone(empty["next_available_at"])
        self.assertEqual((empty["available_slots"], empty["slots_beyond_window"]), ([], 0))
        payload[0]["next-time"] = (self.end + timedelta(days=1)).isoformat()
        self.assertEqual(collector.parse_slots(payload, ["17"], self.start, self.end)["next_available_at"],
                         "2026-09-29T14:42:00+00:00")

    def test_inquicker_slots_after_the_window_are_counted_not_failed(self):
        payload = fixture("saint-francis-hospital-times.json")
        later = [(self.end + timedelta(minutes=m)).isoformat() for m in (0, 15, 15)]
        payload[0]["times"] += later
        value = collector.parse_slots(payload, ["17"], self.start, self.end)
        self.assertEqual(value["slots_beyond_window"], 2)
        self.assertTrue(all(collector.aware(t) < self.end for t in value["available_slots"]))
        payload[0].update({"times": later[:1], "next-time": None})
        value = collector.parse_slots(payload, ["17"], self.start, self.end)
        self.assertEqual((value["available_slots"], value["slots_beyond_window"]), ([], 1))
        self.assertEqual(value["next_available_at"], self.end.isoformat())

    def test_saint_francis_evidence_keeps_only_parsed_slot_fields(self):
        times = fixture("saint-francis-hospital-times.json")
        times[0]["links"] = {"self": "https://example.invalid/unexpected"}
        row, _ = self.saint_francis_row(times)
        self.assertEqual([set(r) for r in row["source_value"]], [set(collector.SLOT_FIELDS)])
        self.assertEqual(row["source_value"][0]["times"], fixture("saint-francis-hospital-times.json")[0]["times"])

    def test_saint_francis_fetch_reads_verified_facility_schedule_and_slots_without_booking(self):
        for times, state in [(fixture("saint-francis-hospital-times.json"), "available"),
                             ([{"schedule-id": "17", "appointment-type-id": "", "times": [], "next-time": None}], "unavailable")]:
            row, session = self.saint_francis_row(times)
            self.assertEqual(row["status"], state)
            calls = session.request.call_args_list
            self.assertEqual([c.args[0] for c in calls], ["GET"] * 2)
            # The facility is only returned when explicitly included; no separate lookup.
            self.assertEqual(calls[0].kwargs["params"]["include"], "facility")
            self.assertEqual(calls[0].kwargs["params"]["filter[facility_id]"], "953125689")
            self.assertEqual(calls[1].kwargs["params"]["schedule_ids[]"], ["17"])
            self.assertNotIn("ephemeral", json.dumps(row))

    def test_saint_francis_request_carries_the_central_date_after_utc_midnight(self):
        # The source lists the day written in `from`; a UTC date is tomorrow after 6 or 7 pm Central.
        for now, sent_from, sent_to, slot in [
                ("2026-12-17T00:06:07+00:00", "2026-12-16T18:06:07-06:00", "2026-12-17T18:06:07-06:00",
                 "2026-12-16T19:00:00-06:00"),
                ("2026-09-28T00:06:07+00:00", "2026-09-27T19:06:07-05:00", "2026-09-28T19:06:07-05:00",
                 "2026-09-27T20:00:00-05:00")]:
            session = Mock()
            responses = [Mock(), Mock()]
            times = [{"schedule-id": "17", "appointment-type-id": "", "times": [slot], "next-time": slot}]
            for response, payload in zip(responses, [fixture("saint-francis-hospital-schedules.json"), times]):
                response.json.return_value = payload
            session.request.side_effect = responses
            with self.subTest(now=now), patch.object(collector, "utcnow", return_value=collector.aware(now)):
                row = collector.fetch_saint_francis(session, "ephemeral", "saint-francis-memphis", now)
                params = session.request.call_args_list[1].kwargs["params"]
                self.assertEqual((params["from"], params["to"]), (sent_from, sent_to))
                # Stored windows and slots stay in UTC, as in earlier rows.
                self.assertEqual(row["value"]["window_start"], now)
                self.assertEqual(row["value"]["next_available_at"],
                                 collector.aware(slot).isoformat())

    def test_inquicker_empty_listing_with_blank_next_time_is_no_slots_not_a_failure(self):
        # Response body captured 2026-12-17 for a day with no listed slots.
        captured = json.loads('[{"schedule-id":"17","appointment-type-id":"","next-time":"","times":[]}]')
        value = collector.parse_slots(captured, ["17"], self.start, self.end)
        self.assertIsNone(value["next_available_at"])
        self.assertEqual(value["available_slots"], [])
        row, _ = self.saint_francis_row(captured)
        self.assertEqual((row["status"], row["reason"]), ("unavailable", "no_slots_returned"))
        self.assertEqual(row["source_value"][0]["next-time"], "")
        captured[0]["next-time"] = "soon"
        with self.assertRaises(ValueError):
            collector.parse_slots(captured, ["17"], self.start, self.end)

    def test_invalid_forrest_widget_fails_the_facility_but_keeps_its_evidence(self):
        response = Mock(text=self.forrest)
        with patch.object(collector, "methodist_payload", return_value=self.methodist), \
             patch.object(collector, "methodist_widget", return_value=self.widget()[0]), \
             patch.object(collector, "inquicker_token", side_effect=requests.Timeout()), \
             patch.object(collector, "request", return_value=response):
            records, summary = collector.collect(self.start)
        attempt = summary["attempts"]["forrest-city"]
        self.assertEqual((attempt["state"], attempt["error_code"], attempt["error_detail"]),
                         ("failed", "invalid_source_value", "negative_wait_sentinel"))
        self.assertEqual(attempt["collected_metrics"], ["published_wait"])
        self.assertEqual(len(records), 11)

    def test_inquicker_wrong_missing_duplicate_past_and_naive_slots_are_rejected(self):
        payload = fixture("saint-francis-hospital-times.json")
        for bad in ({}, [], [None], payload + payload):
            with self.subTest(bad=bad), self.assertRaises((ValueError, TypeError)):
                collector.parse_slots(bad, ["17"], self.start, self.end)
        for field, value in [("schedule-id", "18"), ("times", None),
                             ("times", ["2026-09-27T10:30:00"]),
                             ("next-time", "2026-09-26T10:30:00-05:00"),
                             ("times", ["2026-09-26T10:30:00-05:00"]),
                             ("appointment-type-id", "unexpected")]:
            bad = copy.deepcopy(payload)
            bad[0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                collector.parse_slots(bad, ["17"], self.start, self.end)

    def test_forrest_negative_widget_is_invalid_and_zero_is_kept(self):
        wait = collector.parse_forrest(self.forrest, BATCH)
        self.assertEqual((wait["metric"], wait["status"]), ("published_wait", "invalid"))
        self.assertEqual(wait["reason"], "negative_wait_sentinel")
        self.assertEqual(wait["source_value"],
                         {"widget_text": "Current ER Wait Time: -1 Minutes Learn More", "matches": ["-1"]})
        self.assertIsNone(wait["value"])
        for minutes in (0, 13):
            wait = collector.parse_forrest(self.forrest.replace("<span>-1", f"<span>{minutes}"), BATCH)
            self.assertEqual(wait["value"], {"minutes": minutes})
        wait = collector.parse_forrest(self.forrest.replace("wait-time-menu", "changed"), BATCH)
        self.assertEqual(wait["status"], "invalid")
        with self.assertRaises(ValueError):
            collector.parse_forrest("<h1>Access denied</h1>", BATCH)

    def test_forrest_conflicting_widgets_and_script_text_are_not_trusted(self):
        html = self.forrest + '<h4 class="wait-time-menu">Current ER Wait Time: 20 Minutes</h4>'
        self.assertEqual(collector.parse_forrest(html, BATCH)["status"], "invalid")
        html = (self.forrest.replace("wait-time-menu", "changed") +
                '<script>document.write("<h4 class=\\"wait-time-menu\\">Current ER Wait Time: 5 Minutes</h4>")</script>')
        self.assertEqual(collector.parse_forrest(html, BATCH)["status"], "invalid")

    def test_forrest_keeps_trimmed_text_when_the_wording_changes(self):
        wait = collector.parse_forrest(self.forrest.replace("Minutes", "Mins"), BATCH)
        self.assertEqual(wait["status"], "invalid")
        self.assertEqual(wait["source_value"], {"widget_text": "Current ER Wait Time: -1 Mins Learn More", "matches": []})
        wait = collector.parse_forrest(self.forrest.replace("Learn More", "x" * 500), BATCH)
        self.assertEqual(len(wait["source_value"]["widget_text"]), collector.WIDGET_CHARS)

    def test_partial_outage_preserves_other_facilities_and_records_all_attempts(self):
        with patch.object(collector, "methodist_payload", return_value=self.methodist), \
             patch.object(collector, "methodist_widget", return_value=self.widget()[0]), \
             patch.object(collector, "inquicker_token", side_effect=requests.Timeout()), \
             patch.object(collector, "request", side_effect=requests.HTTPError()):
            records, summary = collector.collect(self.start)
        self.assertEqual(len(records), 10)
        self.assertEqual(summary["success"], 5)
        self.assertEqual(summary["failed"], 3)
        self.assertEqual(set(summary["attempts"]), set(collector.EXPECTED))
        self.assertEqual(summary["attempts"]["forrest-city"]["error_code"], "request_failed")
        self.assertEqual(summary["attempts"]["forrest-city"]["error_detail"], "http_error")
        self.assertEqual(summary["attempts"]["saint-francis-bartlett"]["error_detail"], "timeout")
        self.assertIsNone(summary["attempts"]["methodist-north"]["error_detail"])
        self.assertIsInstance(summary["duration_ms"], int)

    def test_attempts_record_http_status_and_the_failed_check_but_no_source_text(self):
        blocked = requests.HTTPError(response=Mock(status_code=403))
        with patch.object(collector, "methodist_payload",
                          side_effect=collector.SourceError("ambiguous reason for visit")), \
             patch.object(collector, "inquicker_token", side_effect=requests.ConnectTimeout()), \
             patch.object(collector, "request", side_effect=blocked):
            _, summary = collector.collect(self.start)
        attempts = summary["attempts"]
        self.assertEqual({k: attempts["forrest-city"][k] for k in ("error_code", "error_detail", "http_status")},
                         {"error_code": "request_failed", "error_detail": "http_error", "http_status": 403})
        self.assertEqual((attempts["saint-francis-memphis"]["error_detail"],
                          attempts["saint-francis-memphis"]["http_status"]), ("timeout", None))
        self.assertEqual((attempts["methodist-north"]["error_code"], attempts["methodist-north"]["error_detail"]),
                         ("invalid_response", "ambiguous reason for visit"))
        # A non-JSON body is an invalid response, not a failed request.
        response = requests.Response()
        response._content = b"<html>Access denied</html>"
        with self.assertRaises(collector.SourceError) as caught:
            collector.json_body(response)
        self.assertEqual(collector.diagnose(caught.exception),
                         {"error_code": "invalid_response", "error_detail": "invalid JSON", "http_status": None})
        self.assertEqual(collector.diagnose(KeyError("next-time"))["error_detail"], "missing field next-time")
        self.assertEqual(collector.diagnose(ValueError("Invalid isoformat string: 'source text'"))["error_detail"],
                         "invalid value")
        with self.assertRaises(collector.SourceError) as caught:
            collector.aware("source text")
        self.assertEqual(str(caught.exception), "invalid timestamp")

    def test_latency_is_timed_per_facility_and_includes_the_shared_bootstrap(self):
        # Every clock read advances 100 ms.
        with patch.object(collector, "methodist_payload", return_value=self.methodist), \
             patch.object(collector, "methodist_widget", return_value=self.widget()[0]), \
             patch.object(collector, "inquicker_token", side_effect=requests.Timeout()), \
             patch.object(collector, "request", return_value=Mock(text=self.forrest.replace("<span>-1", "<span>7"))), \
             patch.object(collector.time, "monotonic", side_effect=itertools.count(0, 0.1)):
            records, _ = collector.collect(self.start)
        latency = {(r["facility"], r["metric"]): r["latency_ms"] for r in records}
        # Methodist rows: the fetch their measure shares (100 ms) plus their own parse (100 ms).
        self.assertEqual({latency[f, m] for f in collector.METHODIST for m in collector.EXPECTED[f]}, {200})
        self.assertEqual(latency["forrest-city", "published_wait"], 100)

    def test_deadline_skips_network_and_reports_all_facilities(self):
        context = Mock()
        context.get_remaining_time_in_millis.return_value = 22000
        with patch.object(collector.requests, "Session") as session:
            records, summary = collector.collect(self.start, context)
        session.return_value.__enter__.return_value.request.assert_not_called()
        # Sites can see who is calling and how to reach the project.
        session.return_value.__enter__.return_value.headers.update.assert_called_once_with(
            {"User-Agent": collector.USER_AGENT})
        self.assertIn("+https://github.com/jpbranson/mem-ed-wait-times", collector.USER_AGENT)
        self.assertEqual(records, [])
        self.assertEqual(summary["failed"], 8)
        self.assertEqual({a["error_code"] for a in summary["attempts"].values()}, {"collection_deadline"})

    def test_storage_is_separate_and_retains_invalid_evidence(self):
        s3 = MemoryS3()
        records = [collector.parse_forrest(self.forrest, BATCH)]
        key = collector.store_batch(s3, "data", records, {"batch_id": BATCH})
        self.assertTrue(key.startswith("raw/er_publications/dt=2026-09-27/"))
        stored = [json.loads(line) for line in s3.objects["data", key]["Body"].splitlines()]
        self.assertEqual(stored, records)
        self.assertEqual(len(s3.objects), 2)
        self.assertFalse(any("ed_wait/" in key or "latest.json" in key for _, key in s3.objects))

    def test_all_failed_lambda_writes_diagnostics_before_raising(self):
        s3 = MemoryS3()
        attempt = {"state": "failed", "error_code": "request_failed", "error_detail": "http_error", "http_status": 403}
        summary = {"batch_id": BATCH, "success": 0, "partial": 0, "failed": 8, "attempts": {"forrest-city": attempt}}
        with patch.object(collector, "collect", return_value=([], summary)), \
             patch.object(collector.boto3, "client", return_value=s3), \
             patch.dict(os.environ, {"BUCKET": "data"}), \
             self.assertLogs(collector.LOGGER, "INFO") as logs:
            with self.assertRaisesRegex(RuntimeError, "diagnostics stored"):
                collector.lambda_handler({}, None)
        self.assertEqual(len(s3.objects), 1)
        self.assertTrue(next(iter(s3.objects))[1].startswith("operations/er_publications/"))
        self.assertIn("regional_collection_summary", logs.output[0])
        self.assertIn("regional_facility_failed facility=forrest-city code=request_failed "
                      "detail=http_error http_status=403", logs.output[1])
        # Lambda leaves the root logger at WARNING; the module logger must still emit INFO.
        self.assertEqual(collector.LOGGER.level, logging.INFO)

    def test_cli_creates_the_output_folder_before_collecting(self):
        summary = {"batch_id": BATCH, "success": 8, "partial": 0, "failed": 0}
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder, "new", "batch.json")

            def fake_collect():
                self.assertTrue(target.parent.is_dir())
                return [], summary
            with patch.object(collector, "collect", side_effect=fake_collect), \
                 patch.object(sys, "argv", ["regional_collector", "--output", str(target)]):
                self.assertEqual(collector.main(), 0)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")),
                             {"summary": summary, "observations": []})

    def all_record_kinds(self):
        """Every status each parser can produce, built from the captured fixtures. collect()
        fills latency_ms, so it is set here before schema validation."""
        records = [collector.parse_methodist(self.methodist, slug, BATCH) for slug in collector.METHODIST]
        for fields in ({"CanShowWaitInfo": False}, {"WaitTime": -1}, {"MaxValueHit": "false"},
                       {"WaitTime": 0, "WaitTimeLower": None},
                       {"WaitTime": 120, "WaitTimeLower": None, "MaxValueHit": True}):
            self.methodist = fixture("methodist.json")
            self.university().update(fields)
            records.append(self.methodist_record())
        empty = {"schedule-id": "17", "appointment-type-id": "", "times": [], "next-time": None}
        for times in (fixture("saint-francis-hospital-times.json"), [empty],
                      [{**empty, "next-time": (self.end + timedelta(days=1)).isoformat()}],
                      [{**empty, "times": [(self.end + timedelta(hours=1)).isoformat()]}]):
            records.append(self.saint_francis_row(times)[0])
        for html in (self.forrest, self.forrest.replace("<span>-1", "<span>0"),
                     self.forrest.replace("wait-time-menu", "changed")):
            records.append(collector.parse_forrest(html, BATCH))
        records += [collector.parse_methodist_average(self.widget()[0], slug, BATCH) for slug in collector.METHODIST]
        for html in (self.widget_html.replace('<span class="waitTimeNumber">24</span>', "Closed"),
                     self.widget_html.replace('class="waitTimeSection" data-timebracket="5"', "")):
            records += [collector.parse_methodist_average(self.widget(html)[0], slug, BATCH)
                        for slug in ("methodist-university", "methodist-south")]
        for record in records:
            record["latency_ms"] = 1
        return records

    def test_schema_accepts_every_record_kind_and_rejects_fake_waits(self):
        schema = json.loads(Path("docs/er-publication.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        records = self.all_record_kinds()
        self.assertEqual({(r["metric"], r["status"]) for r in records}, {
            ("estimated_wait_range", "available"), ("estimated_wait_range", "unavailable"),
            ("estimated_wait_range", "invalid"), ("arrival_slots", "available"), ("arrival_slots", "unavailable"),
            ("published_wait", "available"), ("published_wait", "invalid"),
            ("average_wait", "available"), ("average_wait", "invalid")})
        for record in records:
            with self.subTest(metric=record["metric"], status=record["status"], reason=record["reason"]):
                validator.validate(record)
        bad = copy.deepcopy(records[0]); bad["wait_minutes"] = 10
        self.assertTrue(list(validator.iter_errors(bad)))
        bad = copy.deepcopy(records[0]); bad["latency_ms"] = None
        self.assertTrue(list(validator.iter_errors(bad)))
        wait = next(r for r in records if r["metric"] == "published_wait")
        bad = copy.deepcopy(wait); bad["value"] = {"minutes": -1}
        self.assertTrue(list(validator.iter_errors(bad)))
        average = next(r for r in records if r["metric"] == "average_wait")
        bad = copy.deepcopy(average); bad["value"] = {"lower_minutes": 5, "upper_minutes": 20, "lower_bound_only": False}
        self.assertTrue(list(validator.iter_errors(bad)))
        bad = copy.deepcopy(average); bad["source_value"] = {"widget_text": "1 hr 25 min", "matches": []}
        self.assertTrue(list(validator.iter_errors(bad)))
        closed = next(r for r in records if r["metric"] == "arrival_slots" and r["status"] == "unavailable")
        bad = copy.deepcopy(closed); bad["value"]["slots_beyond_window"] = 1
        self.assertTrue(list(validator.iter_errors(bad)))


if __name__ == "__main__":
    unittest.main()
