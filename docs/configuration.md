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
