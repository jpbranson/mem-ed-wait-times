"""Collect raw observations, retain attempt diagnostics, and publish freshness."""

import json
import logging
import os
import re
import time
from datetime import datetime, timezone

import boto3
import requests

from edwait.data import METRIC, registry, validate_record
from edwait.latest import publish_latest

logger = logging.getLogger()
logger.setLevel(logging.INFO)
BASE_URL = "https://sites.bmhcc.org/api/waittimes/waittimes.php"
FACILITIES = [f["slug"] for f in registry()]
PUBLIC_ATTEMPT_FIELDS = ("batch_id", "attempted_at", "state", "error_code")


class ResponseError(ValueError):
    """A response that failed a check. Its message is a fixed phrase from this module, so the
    attempt summary can store it; exception text that might quote the source is never stored."""

    def __init__(self, detail, http_status):
        super().__init__(detail)
        self.http_status = http_status


def json_kind(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string" if value.strip() else "empty string"
    return "array" if isinstance(value, list) else "object"


def build_key(batch_dt):
    return f"raw/ed_wait/dt={batch_dt:%Y-%m-%d}/{batch_dt:%Y%m%dT%H%M%SZ}.jsonl"


def fetch_facility(session, fac, batch_id):
    response = session.get(BASE_URL, params={"fac": fac}, timeout=(3, 7))
    response.raise_for_status()
    observed_at = datetime.now(timezone.utc).isoformat()
    status = response.status_code
    try:
        payload = response.json()
    except requests.exceptions.JSONDecodeError as exc:
        exc.response = response
        raise
    if not isinstance(payload, dict):
        raise ResponseError(f"not an object ({json_kind(payload)})", status)
    if not payload:
        raise ResponseError("empty object", status)
    records = []
    for key, value in payload.items():
        # Accept integer strings without silently truncating decimals or booleans.
        if not (type(value) is int or isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip())):
            raise ResponseError(f"non-integer metric ({json_kind(value)})", status)
        records.append(validate_record({"facility": fac, "metric": key, "wait_minutes": int(value),
                                        "observed_at": observed_at, "batch_id": batch_id,
                                        "latency_ms": round(response.elapsed.total_seconds() * 1000)}))
    return records


def diagnose(error):
    """Attempt fields for a failed fetch. Details are fixed phrases, never source text."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(error, requests.RequestException):
        code = "request_failed"
        # requests' decode error is a RequestException, so a non-JSON body has always been
        # counted as request_failed; the code keeps that meaning and the detail tells them apart.
        if isinstance(error, requests.exceptions.JSONDecodeError):
            detail = "invalid JSON"
        elif isinstance(error, requests.HTTPError):
            detail = "http_error"
        elif isinstance(error, requests.Timeout):
            detail = "timeout"
        elif isinstance(error, requests.ConnectionError):
            detail = "connection_error"
        else:
            detail = "request_error"
    else:
        code = "invalid_response"
        if isinstance(error, ResponseError):
            detail, status = str(error), error.http_status
        else:
            detail = "unexpected value type" if isinstance(error, TypeError) else "invalid value"
    return {"error_code": code, "error_detail": detail, "http_status": status}


def collect(batch_dt, context=None):
    batch_id, records, attempts = batch_dt.isoformat(), [], {}
    with requests.Session() as session:
        session.headers.update({"User-Agent": "Mozilla/5.0"})
        for fac in FACILITIES:
            attempt = {"batch_id": batch_id, "attempted_at": datetime.now(timezone.utc).isoformat(),
                       "state": "failed", "error_code": None, "error_detail": None, "http_status": None}
            if context and context.get_remaining_time_in_millis() < 25000:
                attempt["error_code"] = "collection_deadline"
            else:
                try:
                    fetched = fetch_facility(session, fac, batch_id)
                    records.extend(fetched)
                    if any(r["metric"] == METRIC for r in fetched):
                        attempt["state"] = "success"
                    else:
                        attempt["error_code"] = "expected_metric_missing"
                except (requests.RequestException, ValueError, TypeError) as exc:
                    attempt.update(diagnose(exc))
                time.sleep(0.5)
            attempts[fac] = attempt
            if attempt["state"] == "failed":
                logger.warning("facility_collection_failed facility=%s code=%s detail=%s http_status=%s",
                               fac, attempt["error_code"], attempt["error_detail"], attempt["http_status"])
    return records, attempts


def to_jsonl(records):
    return "\n".join(json.dumps(r, allow_nan=False) for r in records) + "\n"


def lambda_handler(event, context):
    s3 = boto3.client("s3")
    bucket = os.environ["BUCKET"]
    # Required at deployment: fail clearly instead of silently disabling live data.
    latest_bucket = os.environ["LATEST_BUCKET"]
    stale_after = int(os.environ.get("STALE_AFTER_SECONDS", "1800"))
    if stale_after <= 0:
        raise ValueError("STALE_AFTER_SECONDS must be positive")
    batch_dt = datetime.now(timezone.utc)
    records, attempts = collect(batch_dt, context)
    key = build_key(batch_dt)
    if records:
        s3.put_object(Bucket=bucket, Key=key, Body=to_jsonl(records).encode(), ContentType="application/x-ndjson")
    summary = {"schema_version": 1, "batch_id": batch_dt.isoformat(), "metric": METRIC,
               "generated_at": datetime.now(timezone.utc).isoformat(), "records": len(records),
               "expected_facilities": len(FACILITIES),
               "succeeded": sum(a["state"] == "success" for a in attempts.values()),
               "failed": sum(a["state"] == "failed" for a in attempts.values()), "attempts": attempts}
    s3.put_object(Bucket=bucket, Key=key.replace("raw/ed_wait/", "operations/collection/").replace(".jsonl", ".json"),
                  Body=json.dumps(summary).encode(), ContentType="application/json")
    logger.info("collection_summary %s", json.dumps({k: v for k, v in summary.items() if k != "attempts"}))
    # latest.json is public and its schema fixes the attempt fields; the diagnostics stay in the summary.
    public_attempts = {slug: {k: a[k] for k in PUBLIC_ATTEMPT_FIELDS} for slug, a in attempts.items()}
    artifact = publish_latest(s3, latest_bucket, records, public_attempts, registry(),
                              freshness={"stale_after_seconds": stale_after})
    logger.info("latest_published coverage=%s", json.dumps(artifact["coverage"]))
    if not summary["succeeded"]:
        raise RuntimeError("No expected wait metrics collected; failure artifact published")
    return {"records": len(records), "key": key, "coverage": artifact["coverage"]}


if __name__ == "__main__":
    print(lambda_handler({}, None))
