---
type: Data Contract
title: S3 bucket reference
description: Layout, record contracts, reading rules and verification history for the data bucket mem-ed-wait-times and the website bucket mem-ed-wait-times-dashboard.
tags: [s3, storage, data-contract]
status: stable
generated:
  by: claude-code/claude-fable-5-2
  at: 2026-12-18T20:55:00Z
---

# S3 bucket reference

Contract updated: 2026-09-14 for M0 and M1; deployed 2026-09-22 with the M2 static
interface. M4 added stability fields to `comparisons.json` on 2026-09-24 (pushed as
`8242ad1`, deployed by the 03:17 UTC build). [Production verification](aws-deployment-2026-09-22.md) confirms latest,
comparisons, travel, static assets, and compaction metadata. No record schema
changed during rollout. Earlier record sampling below remains dated 2026-09-11
(three objects, 1,960 records); the 2026-09-14 schedule/policy checks remain
historical evidence. Existing schedules and public read policy were preserved.
2026-09-27 adds documentation/schema for the separate regional publication
collector's storage prefixes; that collector was deployed the same day and writes
to them every 15 minutes. The same day, `latest.json` gained an optional `health`
block (PR #1, `e671c6b`), live since collector version 3 was deployed at 19:25 UTC.

## Overview

| Bucket | Purpose | Contents |
| --- | --- | --- |
| `s3://mem-ed-wait-times/` | Source data for ED wait-time analysis | Raw JSON Lines batches, daily gzip copies, and collection attempt summaries; since 2026-09-27 also the regional collector's raw publication records and run summaries (`raw/er_publications/`, `operations/er_publications/`) |
| `s3://mem-ed-wait-times-dashboard/` | Dashboard hosting | Rendered HTML, supporting assets, website-owned `comparisons.json`/`travel.json`, and independently published `data/latest.json`; verified deployed 2026-09-22 |

The machine-readable [ED wait record schema](ed-wait.schema.json) describes one
JSON object per line in both raw and compacted data. The dashboard bucket is
documented by its object layout below; its website files do not share a tabular
record schema. The new [latest artifact schema](latest.schema.json) embeds the
same six-field observation under each facility's `last_success`.
M1's [comparison schema](comparisons.schema.json) defines a separate derived
artifact; it does not change raw, compacted, attempt, or latest records.

Schema `$id` values under `mem-ed-wait-times.example` are identifiers, not hosted
download endpoints. Use the checked-in schemas and register the observation schema
when validating latest artifacts, as shown in [contract tests](../tests/test_contracts.py).

## Data bucket: `mem-ed-wait-times`

### Facility directory versus wait observations

The [map-directory addition](map-facilities-2026-09-27.md), published on 2026-09-27,
adds eight ERs labeled **No published wait time** to `edwait/facilities.json`.
Each has `collection_enabled: false` and a dated `wait_time_reporting` finding.
The full directory contains 28 facilities; the default `registry()` and collection
roster remain the original 20. The built HTML embeds the eight listings separately
for map display; they create no raw rows, collection attempts, latest entries,
comparisons or travel entries. No new S3 object, schedule, or observation-schema
change is required. The six-field [raw schema](ed-wait.schema.json) remains
unchanged: an absent public wait is metadata, not a numeric observation.

### Object layout and encoding

The separate [regional collector](regional-collector.md), deployed 2026-09-27 as
Lambda `ed-wait-regional` (EventBridge rule `regional_15`, every 15 minutes), has
its own storage:

```text
raw/er_publications/dt=YYYY-MM-DD/YYYYMMDDTHHMMSSffffffZ.jsonl
operations/er_publications/dt=YYYY-MM-DD/YYYYMMDDTHHMMSSffffffZ.json
```

Its 13 expected observations are a range and an average wait for each of five
Methodist facilities, two Saint Francis arrival-slot listings and Forrest City's
wait widget (its pledge has not been collected since 2026-09-27). Batches before
17:21 UTC on 2026-12-09 hold eight, without the Methodist averages. [er-publication.schema.json](er-publication.schema.json) defines normalized
values, original source evidence, unavailable/invalid states and source provenance.
Raw is UTF-8 `application/x-ndjson`; summary is `application/json`. Filenames and
partitions use UTC batch start, including microseconds in filenames. Attempt
summaries include all eight facilities, even failed requests, each with an error
code, a collector-defined detail and any HTTP status; the summary also records the
run's duration. An all-failed run writes diagnostics before raising. A successful
batch stores about 12.5 KB (about 9 KB before 2026-12-09). The first objects were written by a manual run at
17:19:41 UTC on 2026-09-27 and by the first scheduled run at 17:21:06 UTC; the
function's role can only put objects under these two prefixes.

These prefixes are outside the Baptist reader and compactor. They do not extend
the six-field `ed_wait` contract, feed `latest.json`, or alter the registry's
20-facility analytical roster. The descriptions below apply to Baptist storage.

```text
s3://mem-ed-wait-times/
  raw/ed_wait/dt=YYYY-MM-DD/YYYYMMDDTHHMMSSZ.jsonl
  compacted/ed_wait/dt=YYYY-MM-DD/data.jsonl.gz
  operations/collection/dt=YYYY-MM-DD/YYYYMMDDTHHMMSSZ.json
```

| Property | Raw | Compacted |
| --- | --- | --- |
| Object granularity | One collection batch | One day's collected raw records |
| Serialization | UTF-8 JSON Lines; one object per line, with a trailing newline | The same JSON Lines, compressed with gzip |
| S3 `ContentType` | `application/x-ndjson` | `application/x-ndjson` |
| S3 `ContentEncoding` | Unset in inspected objects | `gzip` |
| Partition | `dt=YYYY-MM-DD`, from the batch's UTC start date | Same date as the source raw partition |

`dt` is part of the object key, not a field inside each record. The raw filename
uses the batch start time in UTC, at second precision. The `batch_id` field keeps
the full ISO timestamp. A facility observation can occur after the batch's start
date if collection crosses midnight.

### Record fields

All six fields are required and non-null in the repository producer and all
inspected records. No additional fields are emitted by the repository producer.

| Field | JSON type | Meaning |
| --- | --- | --- |
| `facility` | string | Facility slug sent as the upstream API's `fac` parameter, e.g. `arlington` |
| `metric` | string | Key returned by the upstream API. All inspected records use `CV_ED_Wait`; the producer accepts other keys too. |
| `wait_minutes` | integer | Upstream integer or integer string, stored in minutes; M0 rejects decimals, booleans, and null instead of truncating them |
| `observed_at` | string, date-time | UTC time recorded after the facility HTTP response succeeds, e.g. `2026-09-11T00:08:51.380937+00:00` |
| `batch_id` | string, date-time | UTC collection start timestamp shared by every record in a batch; this is not a UUID |
| `latency_ms` | integer | Python Requests `response.elapsed` converted to milliseconds and rounded; measures the facility HTTP request through response headers |

One record represents one facility and one API metric in one collection batch.
The expected logical key is `(batch_id, facility, metric)`; storage and compaction
retain all records. The shared reader normalizes batch timestamps to UTC for
key comparison and deduplicates, without modifying stored observations. Among
duplicates, the latest `observed_at` wins, then the lexicographically largest
source object key, then the last line. Duplicate and conflicting counts are
reported to operators.

The producer does not define valid ranges or sentinel meanings for
`wait_minutes`. The samples include zero, so retain it as a numeric value unless
upstream documentation establishes a different meaning. The precise clinical
definition of `CV_ED_Wait` is not defined in this repository.

Actual record from the first inspected raw object:

```json
{
  "facility": "arlington",
  "metric": "CV_ED_Wait",
  "wait_minutes": 34,
  "observed_at": "2026-09-11T00:08:51.380937+00:00",
  "batch_id": "2026-09-11T00:08:50.867368+00:00",
  "latency_ms": 512
}
```

### Facilities

The [facility registry](../edwait/facilities.json)'s 20 collection-enabled records
(`registry()`) supply these stable slugs, all of which appeared in the 2026-09-11
samples:

```text
arlington
childrens
collierville
huntingdon
memphis
tipton
union-city
crittenden
nea
anderson
baptist-medical-center-attala
booneville
calhoun
desoto
golden-triangle
baptist-medical-center-leake
north-mississippi
union-county
baptist-medical-center-yazoo
baptist-medical-center
```

These are configured values, not a closed observation-schema enumeration. Names
and state-level region groupings were checked against Baptist's
[emergency facility listing](https://www.baptistonline.org/services/emergency)
and [Leake page](https://www.baptistonline.org/locations/leake) on 2026-09-14.
`huntingdon` remains the source slug for Carroll County. `America/Chicago` is the
comparison timezone for these locations. Each entry records source URL and
verification date. Since 2026-09-23 each also records official active-status,
service and explicit age evidence and an OpenStreetMap `campus_point`; 18 adult
and 4 child destinations are travel-eligible through labeled campus centers, and
Leake's active status stays `unknown` ([evidence](m2-destinations-2026-09-23.md)).
`coordinates` and `emergency_entrance` remain null for every record. The eight
map-only records (`collection_enabled: false`, with `wait_time_reporting`
and `map_note`; see above) are never collected and are always travel-ineligible.
Regions are states for display, not verified clinical service areas.

A failed facility request is logged and omitted from raw readings but recorded
in the attempt summary and latest artifact. A batch can contain fewer facilities.
When every metric in a response is a valid integer, each one gets its own raw
record; a single non-integer metric rejects the whole response, which is recorded
as an `invalid_response` attempt with no raw rows. `latest.json` and the dashboard
explicitly select `CV_ED_Wait`.

### Reading and combining records

Use [the shared reader](../edwait/data.py), which implements these rules:

1. Supply timezone-aware `[start, end)` boundaries. They are converted to UTC
   and apply to **batch start**, not observation time. Read each intersecting
   batch-date partition. Observations crossing midnight remain with their batch.
   For a later observation-time analysis, read an adequately padded batch window
   before applying observation-time bounds; do not treat partitions as local days.
2. Prefer compacted data only for a closed UTC day when its `source-fingerprint`
   metadata matches the currently listed raw objects. Otherwise use all raw
   objects for that date. An open UTC day always uses raw when available.
   Never concatenate both sources for one date.
3. When only compacted data is available, read it with
   `unverified_no_raw` completeness. With neither source, report a missing
   partition. Neither a raw snapshot nor a matching fingerprint proves every
   scheduled collection ran.
4. Each selected S3 read uses its listed/head ETag in `IfMatch`. An object changed
   during reading or an S3 permission/network failure aborts the read, preventing
   a successful-looking partial build. A malformed gzip/UTF-8 object or JSON line
   is excluded with a rejection count and bounded diagnostic examples.
5. Enforce the six-field schema, timezone-aware times, nonnegative integer
   latency, integer waits (including zero/negative values of unverified meaning),
   matching batch partition, observation at/after batch start, and no observations
   after the supplied read time. Deduplicate with the rule above. Group/filter by
   metric as well as facility. Convert to `America/Chicago` only for display or
   local-time comparisons, including daylight-saving transitions.

M1 preparation reads from UTC midnight 36 days before the run through its current
time, padding the 28-day local baseline and seven rolling display days. The
analysis then filters by observation time; partitions remain UTC batch partitions.
It reports empty inputs and coverage, and breaks chart lines for gaps over
20 minutes. `coverage()` reports per-facility missingness relative to observed
batches, unknown facilities, inter-batch gaps, rejected inputs, duplicates, and
source selection. Missing partitions and gaps are not filled with earlier waits.
Baseline support separately measures observed slots against all eligible local
calendar days, including dates with no batches; see [M1 method](m1-validation.md).

Do not concatenate raw and compacted data for the same date: compacted objects
contain copies of the raw records. The compactor concatenates raw files in object
key order; it does not aggregate, validate, or deduplicate their records. It
overwrites the destination object on rerun and leaves the source raw objects in
place. A compacted object reflects the raw files available at compaction time;
its existence alone does not establish that a day is complete. M0 adds S3 metadata
`source-fingerprint`, `source-object-count`, and `compacted-at`, on the gzip object
itself. The fingerprint is SHA-256 of sorted raw `{Key, ETag, Size}` objects
serialized as JSON with sorted keys and compact separators. Conditional reads
ensure the compactor copies the listed object versions; late raw files or changed
raw ETags invalidate reader preference for the compacted snapshot. Legacy compacted
objects without metadata fall back to raw when possible. Raw provenance is retained.

The compactor defaults to the previous UTC day and also accepts an explicit
`date` value in `YYYY-MM-DD` form. Live schedules were inspected on 2026-09-14
and their enabled state/targets reconfirmed at the 2026-09-22 deployment:

| EventBridge rule | State | Expression | Verified target |
| --- | --- | --- | --- |
| `trigger_15` | Enabled | `rate(15 minutes)` | Lambda `ed-wait-times` |
| `compact_daily` | Enabled | `cron(30 1 * * ? *)` (01:30 UTC daily) | Lambda `ed-wait-compaction` |

The 2026-09-14 inspection found no explicit target input or retry-policy override.
The deployed Lambdas remain Python 3.14 with 60-second timeouts. Schedule configuration does not prove execution
or data completion. M0 reserves time to publish failures when the Lambda deadline
approaches; unattempted facilities receive `collection_deadline`. A process kill,
timeout during a request, or storage failure can still prevent a new artifact;
browser age checks handle that outage. The [2026-09-22 release record](aws-deployment-2026-09-22.md)
separately records a successful scheduled collector run and a manual compaction check.

### Collection attempt summaries (new in M0)

One UTF-8 `application/json` object per completed attempt cycle under
`operations/collection/`, including all-facility failures. Fields are
`schema_version: 1`, `batch_id`, `metric: CV_ED_Wait`, `generated_at`, `records`,
`expected_facilities`, `succeeded`, `failed`, and `attempts` keyed by facility slug.
Each attempt has `batch_id`, `attempted_at`, `state` (`success` or `failed`), and
`error_code` (null, `request_failed`, `invalid_response`,
`expected_metric_missing`, or `collection_deadline`). For a deadline skip,
`attempted_at` is when the skip was recorded, not an HTTP request time.
Success means the expected metric was collected. Other valid metrics can still
be stored in raw when the expected metric is absent. Counts and failure codes
are also emitted as structured `collection_summary`/facility log messages.
No exception text or upstream response body is published.

Since the 20:53 UTC run on 2026-12-18 (Lambda version 4, deployed at 20:41 UTC),
each attempt also carries `error_detail` and `http_status`, both null on success. `error_detail` is a fixed
phrase naming the check that failed, never source text. For `request_failed` it is
`http_error`, `timeout`, `connection_error`, `invalid JSON` or `request_error`. For
`invalid_response` it is `empty object`, `not an object (<kind>)` or
`non-integer metric (<kind>)`, where the kind is `null`, `boolean`, `number`,
`string`, `empty string`, `array` or `object`; any other rejected value is
`invalid value` or `unexpected value type`. `http_status` is the status code of the
response when one was received, so 200 for a body that failed a check. It is null
for timeouts and connection errors, and for the two fallback phrases, which carry
no response. A body that is not JSON keeps the code
`request_failed`, as it always has, and is told apart by its detail.
`expected_metric_missing` and `collection_deadline` attempts carry null for both.
The `facility_collection_failed` log line gains `detail=` and `http_status=`.
Summaries written before the deployment have neither field, and neither is copied
into `latest.json`.

## Website bucket: `mem-ed-wait-times-dashboard`

Deployed output through M1 and the M2 static interface (verified 2026-09-22; later
modules are dated in their comments). A read-only root listing on 2026-09-27 matched
these names, plus Quarto's generated `search.json`:

```text
s3://mem-ed-wait-times-dashboard/
  index.html
  data/latest.json  # new; collector-owned, independent of the render output
  comparisons.json # new in M1; website-owned, prepared before each render
  travel.json      # new in M2; website-owned eligibility and historical movement
  travel.mjs       # M2 comparison UI; routes are never stored in S3
  origin.mjs       # GPS/manual/map selection; selected origin remains transient
  origin-map.mjs   # MapLibre integration; map data comes directly from OpenFreeMap
  origin-map-style.json # static local style, not user data
  vendor/maplibre/ # pinned map renderer, CSS, shared module, worker, licenses
  app.mjs          # live individual comparison entry point
  latest.mjs
  comparisons.mjs
  overview.mjs     # shared time controls and visible-line y-axis scaling
  heatmap.mjs      # M3 difference-from-usual heatmap; reads comparisons.json only
  geo.mjs          # M3 map replay (deployed 2026-09-26); comparisons.json only
  geo-map.mjs      # M3 map markers; tiles come directly from OpenFreeMap, as for origin-map.mjs
  area.mjs         # M4 area counts; reads comparisons.json and data/latest.json only
  latest.css
  fonts/
    inter-latin.woff2
    OFL.txt
    README.md
  site_libs/       # generated Quarto/Bootstrap supporting assets
```

`index.html` has S3 `ContentType: text/html`. The `site_libs/` prefixes hold
supporting Quarto website assets; individual asset filenames can change with
the renderer version. The 2026-09-11 deployment inspection found Bootstrap,
clipboard, quarto-dashboard, quarto-html, quarto-nav, and quarto-search prefixes;
that historical inventory does not describe the current scrolling-page build.
No separate record dataset was observed at the bucket
root in the original sample. Use the data bucket for historical record analysis;
the new latest artifact is a bounded current-reading cache with retained failures.

The repository's deployment workflow renders `dashboard/` with Quarto and syncs
`dashboard/_site/` to this bucket with `--delete --exclude "data/*"`. The exclusion
protects independently published artifacts against both upload and deletion by
the website job ([AWS sync reference](https://docs.aws.amazon.com/cli/latest/reference/s3/sync.html)).
Since 2026-09-24 UTC the AWS EventBridge rule `dashboard_hourly` dispatches the workflow
hourly at minute 17 and supports manual execution; the backup GitHub cron was
removed on 2026-09-27. There
is no push trigger or Lambda deployment step, and the trigger changes no bucket or object.
A dispatch does not guarantee a successful build; see [hourly dispatch](m1-operations.md#hourly-eventbridge-dispatch)
and [refresh troubleshooting](m1-operations.md#refresh-and-troubleshooting).
Deployments are serialized and followed by exact public-build/freshness checks.
[Follow-up evidence](production-followup-2026-09-23.md) distinguishes validation
and publication. No bucket/object/observation schema changed; M5 outputs remain
offline research files outside S3 publication.
Its AWS region setting is
`us-east-1`. On 2026-09-14 the website configuration named `index.html` as index
document, and the bucket policy allowed public `s3:GetObject` on all website
objects, which includes the new data path. No CORS change is needed for same-origin
relative fetches. On 2026-09-22, the
[HTTPS S3 object URL](https://mem-ed-wait-times-dashboard.s3.us-east-1.amazonaws.com/index.html)
and its same-origin latest data were verified, alongside the HTTP website endpoint.
No custom domain or CDN was provisioned. The HTTPS object URL requires
`/index.html`; it does not use S3 website index-document routing.

### Comparison artifact (new in M1)

The website build owns root `comparisons.json`, a complete UTF-8 JSON object
copied by Quarto and uploaded with the website. It is intentionally outside the
collector-owned `data/*` exclusion. No new historical source format or Lambda
write is introduced. [Schema version 1](comparisons.schema.json) records method
`self-comparison-v1`, metric, UTC generation/source timestamps, local timezone,
expiration, policy, reader coverage, operator latency summaries, and all registry
facilities. Each facility contains yesterday/today's local-date models (24 hours
each) and seven rolling days of historical tuples.

Models contain reference date boundaries, group/fallback, support counts,
coverage, median, band, and an empirical `[wait, count]` distribution for live
percentile calculation. Historical tuples contain, in order: observation time,
wait, past-only median, low/high band, minute difference, percentile, contributing
days, coverage, and group. Unsupported comparison values are null; raw published
waits remain visible. Latency describes collected HTTP requests, not patient waits.

M4 (contract change dated 2026-09-24 UTC, deployed the same day with `8242ad1`)
adds a required top-level `stability` object (method `wait-stability-v1`, policy,
and the complete previous-28-local-day source window) and a four-row `stability`
array per facility. Each row gives a 15/30/60/120-minute horizon's overlapping pair
and day counts, the median and 90th percentile absolute change, and the shares of
pairs rising or falling by 10+ minutes. Values are null below support. Schema
version 1 and method `self-comparison-v1` are unchanged, and the browser tolerates
an artifact without these fields. The M4 area view derives counts from the existing
history tuples and adds no S3 object. [M4 validation](m4-validation.md).

Each scheduled/manual build prepares context before Quarto using the M0 reader and writes an atomic
local replacement. A storage/preparation/render failure stops the workflow before
sync, preserving the published version. Browser requests use `cache: no-cache`
every five minutes to revalidate an unchanged object with its ETag, plus manual
refresh/tab visibility. Requests time out after 10 seconds. Sync infers JSON
content type and introduces no explicit context Cache-Control override. The
2026-09-22 public check verified `application/json`, ETags, and no explicit
Cache-Control on comparisons/travel; the comparison artifact was about 2 MB.
Recheck these headers when changing the serving path, particularly when adding a CDN.

Malformed or regressing artifacts fail validation. Current comparisons require
a successful context refresh, generation age below two hours, and time before
`valid_until` (the next local midnight), in addition to M0 live freshness. The
browser retains explicitly dated charts on failure but suppresses current
comparisons. Live readings may be appended in memory between builds, retaining
one observation per cadence slot. Hosting ownership, rollout, and reproduction
commands are in [M1 operations](m1-operations.md); dated replay findings are in
[M1 validation](m1-validation.md).

### Travel context artifact (M2 prototype)

The same preparation read now also produces root `travel.json`, copied by Quarto
beside `comparisons.json`. The website owns it; it is outside the protected
collector `data/*` prefix. [Schema version 1](travel.schema.json) records method
`travel-wait-v1`, source/generation times, fixed policy, eligibility reasons by
adult/child group, each facility's `arrival` kind (`entrance`, `campus` or `null`;
required since 2026-09-23, when labeled campus centers became the fallback while
emergency entrances are unreviewed), and supported 90th percentile absolute changes
in published waits at 15/30/60/120-minute horizons. Recommendations are explicitly
disabled. Contract change dated 2026-09-26 UTC (additive, schema version unchanged,
deployed 2026-09-26 with `87885e4`): each facility also carries a required `arrival_point`, the
latitude/longitude of the routing target named by `arrival` (reviewed entrance or
labeled campus center, both from the public Git registry), or null when `arrival`
is null. The routing gateway reads these so it routes to exactly the destinations
the page compares. They are hospital locations, never user origins; the browser
ignores the field. The two context files have independent atomic replacements and expiry checks.
Correction 2026-09-24 UTC: earlier `absolute_change_p90` values were read from
unsorted changes and were not true percentiles; preparation now sorts first. The
shape is unchanged ([details](m4-validation.md#m2-movement-correction)).
This static artifact and the prototype interface were published on 2026-09-22.
Routing is served only by the local review server and, since 2026-09-26, the
unlinked Cloudflare gateway described below.

No origin, route response, precise location, or routing log is written to S3.
The TomTom integration uses a transient [v2 route response](routes.schema.json)
from `POST /api/routes` (local review server or gateway); it is not an S3 artifact. It returns timing,
distance, requested traffic mode, and nullable delay, with no origins, keys, or
geometry. The ignored local `.cache/tomtom-usage.sqlite3` file stores only a
`requests(day, calls)` table of UTC dates and reserved request counts. Preserve
this usage counter across restarts; it is outside the served website directory.
No provider key is included in website files or collector configuration.
Static S3 hosting does not supply `POST /api/routes` or its `GET /api/routes/status`
availability probe, so the S3 page keeps Compare disabled; the local review server
supplies both. A Cloudflare Worker gateway (`gateway/`, deployed
2026-09-26 UTC at an address not linked publicly) supplies both at its own
origin while passing this bucket's files through unchanged. Its one SQLite Durable
Object stores only a `requests(day, calls)` usage ledger, a `state` row holding
the provider cooldown time and, for the rate limits added and deployed 2026-09-26,
`clients(day, client, at)` rows keyed by a salted hash
of the client network plus that date's random `salts(day, salt)` row; earlier
dates' rows are deleted. No origins, routes, keys or client addresses. It writes
nothing to S3.
See [M2 operations](m2-operations.md#cloudflare-gateway).
The raw six-field observation schema, attempts/latest contracts, and compaction
layout are unchanged by M2. See [M2 operations](m2-operations.md).

### Latest artifact and browser freshness (new in M0)

The collector owns `data/latest.json` in `LATEST_BUCKET`, deployed as
`mem-ed-wait-times-dashboard`. It stores a complete JSON replacement with
`ContentType: application/json` and `CacheControl: no-store, max-age=0`.
The browser requests it with `cache: no-store` every 60 seconds independently of
Quarto; each request times out after 10 seconds. Ages are recomputed every 15
seconds and when the tab becomes visible. Manual refresh is also available.

[Version 1 schema](latest.schema.json): generation/method version, generation time,
metric, freshness policy, source range, coverage counts, and exactly one entry for
each configured facility. Each entry has identity/display metadata,
`last_success` (the unchanged observation or null), `last_attempt` (the attempt's
`batch_id`, `attempted_at`, `state` and `error_code`, or null), and
`reporting_state` (`reporting`, `failed`, or `missing`).
Source range covers the retained successful observation times, which can be old.
Reporting state is collection status, not an assertion of current freshness.
The consumer verifies configured coverage and rejects malformed or regressing
artifacts while retaining its last valid data with a refresh-failure label.

Default settings are expected collection 900 seconds, stale after **1800 seconds
(inclusive)**, polling 60 seconds, request timeout 10 seconds. The collector's
`STALE_AFTER_SECONDS` environment variable configures the stale threshold; other
settings live in `edwait/latest.py` and travel in the artifact. Thirty minutes is
a provisional collection-age policy (two verified schedule intervals), not a
provider update guarantee. Current provider API averaging/update/zero semantics
remain unconfirmed. Repeated equal readings, including zero, remain successful.

An observation is labeled recently collected only when both observation and
artifact are younger than the threshold, timestamps are not in the future,
the latest facility attempt succeeded, and the last browser refresh succeeded.
Stale, missing, collection-failure, and refresh-failure labels can coexist.
Older readings stay visible as last published readings with ages and timestamps.
No build timestamp is used as an observation timestamp.

The `health` object (added 2026-09-27; optional in the schema, so older
artifacts still validate) is read by the project tracker. `status` is `ok` when
every facility would be labeled recently collected at generation time, `warn`
when some would, and `fail` when none would. `last_success_at` is the newest
successful observation (the source range end), `expect_every` the expected
collection interval, and `detail` the count, such as `20/20 facilities current`.
The tracker judges the age of `last_success_at` itself, so a collector that stops
running, or runs without collecting anything, reads as stale.

Publication reads the previous artifact and merges successes and attempts
independently by timestamp. It uses S3 `IfMatch`/`IfNoneMatch` complete replacements
with bounded conflict retries, protecting against out-of-order invocations.
Non-missing read errors, invalid prior JSON, and failed writes leave the old
object intact and fail the invocation. Raw storage and durable attempt summaries
precede public publication. All-facility failure publishes attempt state and then
raises an error. If collection/publication stops entirely, the browser ages the
retained artifact into stale state. Initial deployment has no historical backfill
of `last_success`; a failed facility remains missing until its first success.

See [M0 operations and deployment](m0-operations.md) for packaging, IAM, rollout
order, checks, and the local-versus-deployed validation record.

## Sources and verification

Repository sources:

- [Collector and raw record writer](../mem-ed-lambda.py): `fetch_facility`,
  `build_key`, `collect`, `to_jsonl`, and `lambda_handler`.
- [Daily compactor](../lambda_function.py): `compact` and `lambda_handler`.
- [Shared data reader](../edwait/data.py), [comparison preparation](../edwait/prepare.py),
  and [dashboard](../dashboard/index.qmd).
- [Quarto output configuration](../dashboard/_quarto.yml).
- [Dashboard render and deployment workflow](../.github/workflows/dashboard.yml).

Both Lambda scripts take the data bucket from `BUCKET`. The collector also
requires `LATEST_BUCKET`. Comparison preparation defaults to `mem-ed-wait-times` with a
`BUCKET` override, and the workflow names `mem-ed-wait-times-dashboard` explicitly.
At the 2026-09-22 release, both deployed `BUCKET` values were verified as
`mem-ed-wait-times`; the collector's `LATEST_BUCKET` was set to
`mem-ed-wait-times-dashboard` and `STALE_AFTER_SECONDS` to `1800`.
See the [deployment record](aws-deployment-2026-09-22.md) for scoped permissions.

Historical record samples from 2026-09-11, all within `s3://mem-ed-wait-times/`:

| Object key | Parsed records |
| --- | ---: |
| `raw/ed_wait/dt=2026-09-11/20260911T000850Z.jsonl` | 20 |
| `raw/ed_wait/dt=2026-09-11/20260911T193850Z.jsonl` | 20 |
| `compacted/ed_wait/dt=2026-09-10/data.jsonl.gz` | 1,920 |

Every sampled record had exactly the six documented fields with the documented
JSON types, with no null or missing fields. The raw and compacted content types
and compression metadata matched the code. The bucket roots, recent date
prefixes, website asset prefixes, and dashboard HTML metadata were also checked.
This is a sampled verification, not a full historical inventory or a guarantee
of future upstream values.

To refresh this reference, review the producer and consumer files above, list
recent raw and compacted objects with `aws s3api list-objects-v2`, download a few
with `aws s3api get-object`, and compare parsed records with
[ed-wait.schema.json](ed-wait.schema.json). Apply the schema to each JSON line
after decompression, enabling date-time format validation in your validator.
Add a new dated verification with its sample keys; preserve earlier samples and
their dates instead of relabeling them as current observations.
