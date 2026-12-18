---
type: Runbook
title: M0 operations and deployment
description: How to validate, package and roll out the M0 collector and latest-reading publisher, with ownership, required access and operator checks.
tags: [m0, operations, collector, aws]
status: stable
generated:
  by: claude-code/claude-fable-5-2
  at: 2026-12-18T20:55:00Z
---

# M0 operations and deployment

Implementation date: 2026-09-14. Deployed to production on 2026-09-22 as version 2
of both Lambdas; the collector publishes latest readings and attempts. At 19:25 UTC
on 2026-09-27 the collector `ed-wait-times` was updated to published version 3
(code SHA-256 `BWPrzXeiycGXZthr5WJMgCadvNbgK0rpLrc0Rqzj6QM=`), carrying the
`latest.json` [`health` block](s3-buckets.md) from PR #1 (`e671c6b`, merged two
minutes later); the compactor remains version 2. A read-only check on 2026-10-05
found the live `latest.json` carrying that block. See the
[deployment record](aws-deployment-2026-09-22.md) for permissions, package identity,
preserved schedules and smoke checks, and the
[production follow-up](production-followup-2026-09-23.md) for the operational checks
completed after it.

## Local validation

Use Python 3.12+ (deployed Lambdas use 3.14), Node 22+, and the
[environment setup and platform-specific commands](m1-operations.md#environment-setup).
With that environment activated:

```sh
python -m unittest discover -s tests -v
node --test tests/*.test.mjs
python -m edwait.prepare
quarto render dashboard/ --to html
```

Tests use in-memory S3 and a localhost HTTP server; they do not publish production
objects or call the provider. Since M1, preparation reads S3 through the usual AWS
credential chain; `BUCKET` defaults to `mem-ed-wait-times`. Quarto consumes the
prepared artifact and embeds the registry independently of history. Live values start
missing/loading when `data/latest.json` is absent.
See [M1 operations](m1-operations.md) for comparison preparation and ownership,
and the [AWS release record](aws-deployment-2026-09-22.md) for production validation.
The following M0 evidence predates M1's
comparison view.

The HTTP integration serves fixed HTML and successive latest artifacts, exercises
the production fetch/state/render functions, and verifies a changed reading
without an HTML rebuild. It injects HTTP failure, advances time, verifies stale
and failure labels, then checks recovery. This is local integration evidence,
not a deployed collector-to-public-site check. The AWS CLI dry-run test uses a
local S3 listing fixture to verify excluded objects survive `--delete`, while
ordinary obsolete site files are selected for deletion. Local browser validation
also changed a Python-generated synthetic observation without rebuilding HTML,
then verified 404 failure labels and recovery. All 24 Python and 6 JavaScript
tests passed on 2026-09-14; Quarto 1.10.18 rendered against read-only live history.

## Ownership and required access

| Component | Owns | Access needed |
| --- | --- | --- |
| Collector `ed-wait-times` | Raw, attempts, latest | Put raw/operations in data bucket; Get/Put `data/latest.json` and ListBucket on website bucket for initial missing-object detection |
| Compactor `ed-wait-compaction` | Compacted gzip and snapshot metadata | List/Get raw, Put compacted |
| Quarto job | HTML and website assets | List/Get history; List/Put/Delete website assets through sync with `data/*` exclusion |
| Browser | No writes | Same-origin public Get of `data/latest.json` |

The website policy allowed public Get on all website objects when inspected
2026-09-14 and was preserved at rollout. Operations summaries belong in the data
bucket. These collection/storage paths contain no patient records or user origins;
M2's optional transient origin flow is documented separately in
[its privacy contract](m2-operations.md#destination-and-privacy-contracts).
No CORS change is needed for same-origin requests.

Collector environment: `BUCKET` and `LATEST_BUCKET` are required;
`STALE_AFTER_SECONDS` is optional and defaults to 1800. The compactor requires only
`BUCKET`.

```text
BUCKET=mem-ed-wait-times
LATEST_BUCKET=mem-ed-wait-times-dashboard
STALE_AFTER_SECONDS=1800
```

Missing `LATEST_BUCKET` fails before collection; stale threshold must be positive.
The object key is fixed at `data/latest.json`. See [storage contracts](s3-buckets.md)
for the schema, cache, merge, and freshness rules.

Package both entry points with `edwait/`, including `facilities.json`, and
`requirements.txt` dependencies. Preserve existing handlers
`mem-ed-lambda.lambda_handler` and `lambda_function.lambda_handler`. Example Linux
packaging from the repository root, using a clean build directory and a Python
runtime/architecture matching Lambda (currently Python 3.14 on x86_64):

```sh
python -m pip install -r requirements.txt --target build/lambda
cp mem-ed-lambda.py lambda_function.py build/lambda/
cp -r edwait build/lambda/
cd build/lambda
zip -r ../ed-wait-lambdas.zip . -x '*/__pycache__/*' '*.pyc'
```

Use a clean build directory to avoid stale dependencies. boto3 must support S3
PutObject `IfMatch` and `IfNoneMatch`; local M0 validation used boto3 1.43.93 and
the 2026-09-22 deployed package uses 1.43.100. Dependencies are range-constrained,
not locked, so record the resolved versions/hash for each release. Do not copy
Windows-installed native dependencies into Lambda. The Windows release used
`uv pip install --python .venv/Scripts/python.exe --python-version 3.14 --python-platform x86_64-manylinux2014 --only-binary :all: --target build/<new-release-directory> -r requirements.txt`,
then copied the two handlers and `edwait/` into that directory. Its archive omitted
the generated `bin/` launchers, bytecode, and `__pycache__`; no Windows executable
or DLL was included. Validate archive contents and imports in the unpacked layout.

No historical rewrite is required. Legacy compacted partitions use raw fallback
until a later compaction adds snapshot metadata. The GitHub dashboard workflow
publishes website assets only; Lambda code, IAM, and environment changes are
separate release operations. For the exact existing permissions, environment,
published versions, and rollback evidence, see the [release record](aws-deployment-2026-09-22.md).

## Rollout order

This is a repeatable release checklist. The first rollout is complete; follow the
relevant steps when changing the collector, compactor, or their contracts again.

1. Deploy the workflow's `--exclude "data/*"` protection before independently
   publishing data. Preserve it in manual sync commands and rollback versions.
2. Prepare collector IAM/environment and package the shared module with both
   Lambdas. Keep existing EventBridge schedules. Monitor timeout margins: the
   60-second collector records deadline failures when less than 25 seconds remain
   before starting another request.
3. Deploy collector/compactor. Verify a scheduled run writes raw, operations, and
   schema-valid latest data with no-store headers. A first-run failed facility
   stays missing until its first success. Total facility failure publishes attempt
   state and then raises. Storage errors preserve the prior public object.
4. Render/sync the site. Verify latest's ETag survives deployment and a later
   observation appears on an already-open page without an HTML build. Check
   deployed ages and failure labels. Record deployment time/evidence in the plan.

## Operator checks

- Compare `succeeded + failed` with `expected_facilities`; inspect per-facility
  error codes and structured `collection_summary`/facility logs.
- Review last-success and last-attempt times separately. A new generation time
  does not make an old observation current.
- Review historical diagnostics for missing partitions, batch gaps, facility
  omissions, unknown slugs, rejected inputs, and conflicting duplicates. These
  describe collection coverage, not occupancy or proof of upstream updates.
- Resolve publication IAM/network/schema errors and allow the next collection
  to merge. Do not delete prior state to bypass validation. Raw and operations
  writes precede public publication. Timeouts or process termination can prevent
  operations summaries; inspect Lambda errors alongside completed-attempt data.
- A collector rollback can stop public updates; retained data ages into stale
  state. Keep the website exclusion. M0 itself added no automated production alarms.
- Since 2026-09-27, alarm `baptist-collector-failed-run` fires on any Lambda `Errors`
  in a 15-minute period (the handler raises only when every facility fails, or on a
  crash), and `baptist-collector-stopped` fires after an hour without invocations.
  Both email SNS topic `dashboard-dispatch-alerts`; the user confirmed a new email
  subscription to it that day.
  Disable `baptist-collector-stopped` actions before pausing `trigger_15` on purpose.
- Lambda retries a failed scheduled run, so `baptist-collector-failed-run` also
  emails when the retry recovers. On 2026-12-18 the 02:23 UTC run failed for all 20
  facilities (one `request_failed`, 19 `invalid_response`), the retry at 02:25 UTC
  collected all 20, and no batch was lost; the alarm was `ALARM` from 02:25 to 02:39
  UTC. The stored codes could not say what the source had returned.
- Since 2026-12-18 (Lambda version 4, deployed at 20:41 UTC) a failed attempt also
  records `error_detail` (a fixed phrase for the failed check) and `http_status` in
  its attempt summary and in the `facility_collection_failed` log line; see the
  [attempt summary fields](s3-buckets.md#collection-attempt-summaries-new-in-m0).
  Earlier failures show only their `error_code`. As of that day no failure had
  occurred on the new code, so those fields had only been seen as null.
- Version 4 is version 3's package with only `mem-ed-lambda.py` replaced by the
  file from `cdb311a` (`CodeSha256` `ifLiTQInWrpXWfx97FI0GSYpRtsS0H6sDSuLkkKu21Y=`;
  `requests` 2.34.2 and boto3 1.43.100 unchanged). To roll back, upload version 3's
  code again (`CodeSha256` `BWPrzXeiycGXZthr5WJMgCadvNbgK0rpLrc0Rqzj6QM=`), from
  `aws lambda get-function --qualifier 3` or the local copy
  `build/aws-lambda-20260927-v3.zip`.

The 30-minute threshold is provisional, informed by the verified 15-minute
schedule and the plan's dated cadence assessment. The provider's current API
averaging window, update behavior, and sentinel meanings remain unconfirmed.
