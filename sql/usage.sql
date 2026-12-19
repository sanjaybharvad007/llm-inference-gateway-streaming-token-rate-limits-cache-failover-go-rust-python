-- Reports over the gateway's ledger. Each query is named; llmserve.ledger runs them by name.

-- name: usage_by_key
-- What each key used and what it would be charged.
SELECT r.key,
       count(*)                                                AS requests,
       count(*) FILTER (WHERE outcome = 'ok')                  AS served_by_model,
       count(*) FILTER (WHERE outcome = 'cached')              AS served_from_cache,
       count(*) FILTER (WHERE outcome LIKE 'rate_limited%')    AS rate_limited,
       sum(prompt_tokens)                                      AS prompt_tokens,
       sum(completion_tokens)                                  AS completion_tokens,
       round(sum(prompt_tokens) * p.prompt_per_million / 1e6
           + sum(completion_tokens) * p.completion_per_million / 1e6, 6) AS cost
FROM requests r, prices p
WHERE r.key <> ''
GROUP BY r.key, p.prompt_per_million, p.completion_per_million
ORDER BY cost DESC, r.key;

-- name: outcomes
SELECT outcome, count(*) AS requests, round(100.0 * count(*) / sum(count(*)) OVER (), 2) AS percent
FROM requests
GROUP BY outcome
ORDER BY requests DESC, outcome;

-- name: latency_by_backend
-- Requests the model actually served. Cache hits have no backend latency and are left out.
SELECT backend,
       count(*)                                  AS requests,
       round(quantile_cont(ttft_ms, 0.5), 2)     AS ttft_p50_ms,
       round(quantile_cont(ttft_ms, 0.95), 2)    AS ttft_p95_ms,
       round(quantile_cont(total_ms, 0.5), 2)    AS total_p50_ms,
       round(quantile_cont(total_ms, 0.95), 2)   AS total_p95_ms,
       round(avg(attempts), 3)                   AS mean_attempts
FROM requests
WHERE outcome = 'ok'
GROUP BY backend
ORDER BY backend;

-- name: peak_tokens_per_minute
-- The busiest sliding 60 seconds of each key, to compare with its tokens-per-minute limit. A token
-- bucket that starts full allows up to twice the limit in the first minute and the limit afterwards.
WITH spend AS (
    SELECT key, ts, prompt_tokens + completion_tokens AS tokens FROM requests WHERE key <> ''
), windows AS (
    SELECT key, sum(tokens) OVER (PARTITION BY key ORDER BY ts RANGE BETWEEN 59999 PRECEDING AND CURRENT ROW) AS tokens_60s
    FROM spend
)
SELECT key, max(tokens_60s) AS peak_tokens_in_60s
FROM windows
GROUP BY key
ORDER BY key;

-- name: retries
-- How often a request needed a second model server, and whether it was then served.
SELECT attempts, count(*) AS requests, count(*) FILTER (WHERE outcome = 'ok') AS served
FROM requests
WHERE attempts > 0
GROUP BY attempts
ORDER BY attempts;

-- name: per_second
-- A timeline: requests and failures in each second since the first request.
SELECT (ts - (SELECT min(ts) FROM requests)) // 1000                     AS second,
       count(*)                                                         AS requests,
       count(*) FILTER (WHERE outcome IN ('ok', 'cached'))              AS served,
       count(*) FILTER (WHERE outcome IN ('upstream_error', 'no_backend')) AS failed,
       count(*) FILTER (WHERE attempts > 1)                             AS retried
FROM requests
GROUP BY 1
ORDER BY 1;
