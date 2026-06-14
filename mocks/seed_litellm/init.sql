-- Synthetic LiteLLM OSS schema + data for the local dev stack. Runs
-- automatically on first Postgres init (/docker-entrypoint-initdb.d).
--
-- Tables/columns mirror what LiteLLM OSS creates (quoted CamelCase). The
-- accounting exporter reads ONLY these two tables. end_user is intentionally
-- populated to prove the exporter excludes it (KVKK / cardinality).

CREATE TABLE IF NOT EXISTS "LiteLLM_VerificationToken" (
    "token"     TEXT PRIMARY KEY,   -- hashed API key (joins SpendLogs.api_key)
    "key_alias" TEXT,
    "team_id"   TEXT
);

CREATE TABLE IF NOT EXISTS "LiteLLM_SpendLogs" (
    "request_id"        TEXT PRIMARY KEY,
    "api_key"           TEXT,        -- hashed key
    "model"             TEXT,
    "team_id"           TEXT,
    "end_user"          TEXT,        -- high-cardinality / PII: exporter ignores
    "spend"             DOUBLE PRECISION,
    "total_tokens"      INTEGER,
    "prompt_tokens"     INTEGER,
    "completion_tokens" INTEGER,
    "startTime"           TIMESTAMP,
    "endTime"             TIMESTAMP,   -- request completion; duration = endTime - startTime
    "completionStartTime" TIMESTAMP,   -- first-token time; TTFT = completionStartTime - startTime
    "status"              TEXT         -- "success" / "failure" — drives the error rate
);

-- Three consumers; 'hk-gamma' has NO alias (exercises truncated-hash fallback).
INSERT INTO "LiteLLM_VerificationToken" ("token", "key_alias", "team_id") VALUES
    ('hk-alpha', 'team-alpha-app',   'alpha'),
    ('hk-beta',  'team-beta-batch',  'beta'),
    ('hk-gamma', NULL,               'gamma')
ON CONFLICT DO NOTHING;

-- alpha: heavy interactive user on the 8b model. ~2% failures (g % 50).
INSERT INTO "LiteLLM_SpendLogs"
SELECT 'a-'||g, 'hk-alpha', 'llama-3.1-8b-instruct', 'alpha',
       'enduser-'||(g % 40), 0.0015, 320, 110, 210,
       now() - make_interval(secs => (g * 6)),
       now() - make_interval(secs => (g * 6)) + make_interval(secs => 0.15 + (g % 4) * 0.05),
       now() - make_interval(secs => (g * 6)) + make_interval(secs => 0.05 + (g % 3) * 0.02),
       CASE WHEN g % 50 = 0 THEN 'failure' ELSE 'success' END
FROM generate_series(1, 260) g;

-- beta: batch jobs on the 70b model — reliable, all succeed.
INSERT INTO "LiteLLM_SpendLogs"
SELECT 'b-'||g, 'hk-beta', 'llama-3.1-70b-instruct', 'beta',
       'batch-'||(g % 10), 0.02, 2200, 1800, 400,
       now() - make_interval(secs => (g * 25)),
       now() - make_interval(secs => (g * 25)) + make_interval(secs => 0.8 + (g % 5) * 0.1),
       now() - make_interval(secs => (g * 25)) + make_interval(secs => 0.2 + (g % 4) * 0.05),
       'success'
FROM generate_series(1, 90) g;

-- gamma: light usage on the qwen model, no alias. FLAKY: ~10% failures (g % 10).
INSERT INTO "LiteLLM_SpendLogs"
SELECT 'g-'||g, 'hk-gamma', 'qwen2.5-7b-instruct', 'gamma',
       'svc-'||(g % 5), 0.0008, 180, 60, 120,
       now() - make_interval(secs => (g * 40)),
       now() - make_interval(secs => (g * 40)) + make_interval(secs => 0.1 + (g % 3) * 0.05),
       now() - make_interval(secs => (g * 40)) + make_interval(secs => 0.04 + (g % 2) * 0.02),
       CASE WHEN g % 10 = 0 THEN 'failure' ELSE 'success' END
FROM generate_series(1, 50) g;
