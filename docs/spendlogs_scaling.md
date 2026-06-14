# Scaling LiteLLM `SpendLogs` (per-request store)

The only data that grows with traffic is LiteLLM's per-request `SpendLogs` table
(≈ 1 row per request — e.g. 1.5M rows/month). Prometheus metrics are aggregates and
do **not** grow with request count (see README "Storage, retention & growth").

`SpendLogs` belongs to LiteLLM (we only read it, read-only). These are **DBA-side
suggestions** to keep the deep-analytics SQL fast and storage bounded — apply them
on your LiteLLM Postgres, not from this repo.

## 1. Index the columns the analytics filter on

The deep-analytics dashboard filters by `startTime` (always) and joins on the
hashed key. Without an index, percentile queries over a month scan the whole table.

```sql
-- Speeds up every time-range + percentile query.
CREATE INDEX IF NOT EXISTS idx_spendlogs_starttime
  ON "LiteLLM_SpendLogs" ("startTime");

-- Optional: per-key/time queries (the common deep-analytics pattern).
CREATE INDEX IF NOT EXISTS idx_spendlogs_apikey_starttime
  ON "LiteLLM_SpendLogs" ("api_key", "startTime");
```

At ~1.5M rows/month a single `startTime` index already makes month-range p95 queries
sub-second. Indexes cost some write throughput and disk — usually a good trade here.

## 2. Multi-year: monthly partitioning (only if you keep years of rows)

For a handful of months, a plain indexed table is fine. If you retain **years**,
range-partition by `startTime` so old months can be detached/dropped cheaply and
queries prune to the relevant partitions. LiteLLM creates `SpendLogs` as a plain
table, so this is a migration you'd run deliberately (test first):

```sql
-- Sketch only — adapt to your LiteLLM version's exact column list, and migrate
-- existing data into the partitioned table.
CREATE TABLE "LiteLLM_SpendLogs_p" (LIKE "LiteLLM_SpendLogs" INCLUDING ALL)
  PARTITION BY RANGE ("startTime");

CREATE TABLE "LiteLLM_SpendLogs_2026_06"
  PARTITION OF "LiteLLM_SpendLogs_p"
  FOR VALUES FROM ('2026-06-01') TO ('2026-07-01');
-- ...one partition per month (automate with pg_partman if available).
```

## 3. Retention / archival

If you don't need raw per-request rows forever, drop or archive old data on a
schedule (whole-partition drops are instant; deletes are not):

```sql
DELETE FROM "LiteLLM_SpendLogs" WHERE "startTime" < now() - interval '12 months';
-- or, partitioned:  DROP TABLE "LiteLLM_SpendLogs_2025_06";
```

Tip: archive to cold storage (e.g. a monthly CSV/Parquet export) before dropping if
you may need historical audits.

## What you do NOT need

- A separate metrics database (VictoriaMetrics/Thanos/etc.) for a month of serving
  metrics — Prometheus on a persistent volume already covers it.
- Storing per-request data "on the vLLM side" — vLLM `/metrics` only emits
  aggregates; the per-request truth is `SpendLogs`.
