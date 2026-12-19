# Configuration

The gateway reads one JSON file: `build/gateway -config gateway.json`. See `gateway.example.json`.

| Field | Default | Meaning |
|---|---|---|
| `listen` | `127.0.0.1:8080` | Address to listen on |
| `merges` | required | Tokenizer merges file; must be the one the model servers use |
| `backends` | required | List of `{"name", "url"}` model servers |
| `keys` | required | API key to `{"rpm", "tpm"}`; a limit of 0 or absent means unlimited |
| `cache.capacity` | 0 (off) | Maximum number of cached completions |
| `cache.ttl_seconds` | 300 | How long an entry stays valid |
| `cache.normalise` | false | Ignore letter case and spacing when matching prompts; see finding 6 in the README before enabling |
| `retries` | 0 | Extra attempts on other servers, before anything has been sent to the client |
| `balance` | `least_inflight` | or `round_robin` |
| `breaker_failures` | 3 | Consecutive failures that open a server's breaker |
| `breaker_cooldown_ms` | 2000 | How long an open breaker waits before allowing a trial request |
| `upstream_timeout_ms` | 30000 | Limit for one attempt on one server, start to finish |
| `max_tokens_limit` | 256 | Largest `max_tokens` a request may ask for |
| `ledger` | none | File to append one JSON line per request to |
| `reserve_only` | false | Do not refund unused token reservations. For the experiment in finding 4 only |

## Endpoints

### `POST /v1/completions`

Header `Authorization: Bearer <key>`. Body:

| Field | Default | |
|---|---|---|
| `prompt` | required | |
| `max_tokens` | 32 | |
| `temperature` | 0 | 0 is greedy and cacheable |
| `stream` | false | Server-sent events when true |
| `seed` | 0 | For sampling |

Responses: 200; 400 invalid request; 401 unknown key; 429 limit reached, with `Retry-After` and a body
naming the limit (`requests` or `tokens`); 502 every attempt failed; 503 no server is available.

When streaming, an error after the first token arrives as an event `{"error": "..."}` followed by
`[DONE]`, because the status line has already been sent.

### `GET /health`

Each server's breaker state, requests in flight and counts.

### `GET /metrics`

Counters in the Prometheus text format: requests by outcome, prompt and completion tokens, cache hits and
misses, tokens saved by the cache, retries, and one gauge per server for its breaker.

## Model server

```bash
PYTHONPATH=backend python -m llmserve.server --model artifacts/model --port 9001 --name replica-a
```

`--token-delay-ms N` waits before each token. `--fail-rate F` answers that fraction of requests with 500.
