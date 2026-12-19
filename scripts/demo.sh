#!/usr/bin/env bash
# Start two model servers and the gateway from gateway.example.json, send a few requests, print the usage report.
set -euo pipefail
cd "$(dirname "$0")/.."

[ -x build/gateway ] || make build
[ -f artifacts/model/model.pt ] || make model
rm -f artifacts/ledger.ndjson

export PYTHONPATH=backend
python -m llmserve.server --model artifacts/model --port 9001 --name replica-a --token-delay-ms 20 & A=$!
python -m llmserve.server --model artifacts/model --port 9002 --name replica-b --token-delay-ms 20 & B=$!
build/gateway -config gateway.example.json & G=$!
trap 'kill $A $B $G 2>/dev/null || true' EXIT
for port in 9001 9002 8080; do
  for _ in $(seq 100); do curl -sf 127.0.0.1:$port/health >/dev/null && break; sleep 0.2; done
done

echo "--- a streamed completion"
curl -sN 127.0.0.1:8080/v1/completions -H 'Authorization: Bearer team-a' \
     -d '{"prompt": "the gateway forwarded", "max_tokens": 16, "stream": true}'
echo "--- the same request again: served from the cache"
curl -s 127.0.0.1:8080/v1/completions -H 'Authorization: Bearer team-a' -d '{"prompt": "the gateway forwarded", "max_tokens": 16}'
echo "--- no key"
curl -s 127.0.0.1:8080/v1/completions -d '{"prompt": "hello"}'
echo "--- usage by key, from the ledger"
python - <<'PY'
from llmserve import ledger
con = ledger.connect("artifacts/ledger.ndjson")
for row in ledger.run(con, "usage_by_key"):
    print(row)
PY
