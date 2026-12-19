# Changelog

## 1.0.0

- Rust BPE tokenizer with a C interface, used by the gateway (cgo) and the model servers (ctypes).
- Go gateway: API keys, request and token limits with reservation and refund, response cache, least
  in-flight and round robin balancing, circuit breaker, retry before the first token, ledger, metrics.
- Python model server streaming server-sent events; process harness for tests and experiments.
- TypeScript and Java streaming clients.
- SQL usage, cost, latency and timeline reports on DuckDB.
- Six experiments with results and figures.
