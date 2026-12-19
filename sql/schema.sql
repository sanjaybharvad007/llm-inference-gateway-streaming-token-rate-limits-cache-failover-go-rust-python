-- One row per request the gateway handled, as written to its ledger.
CREATE TABLE requests (
    ts                BIGINT,     -- when the request arrived, milliseconds since 1970
    id                VARCHAR,
    key               VARCHAR,    -- API key; empty for unauthenticated requests
    status            INTEGER,    -- HTTP status sent to the client
    outcome           VARCHAR,    -- ok, cached, rate_limited_requests, rate_limited_tokens, no_backend, upstream_error, bad_request, unauthorized
    prompt_tokens     BIGINT,     -- tokens billed: zero for cache hits and refused requests
    completion_tokens BIGINT,
    cached            BOOLEAN,
    stream            BOOLEAN,
    backend           VARCHAR,
    attempts          INTEGER,    -- model servers tried
    ttft_ms           DOUBLE,     -- time to the first token
    total_ms          DOUBLE
);

-- Price per million tokens. One row.
CREATE TABLE prices (prompt_per_million DOUBLE, completion_per_million DOUBLE);
