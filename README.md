# LLM inference gateway: streaming, token rate limits, response cache and failover

A gateway that sits between clients and a pool of language-model servers, and a set of measurements of the
decisions such a gateway has to make. It authenticates API keys, limits each key in requests per minute and
in **tokens** per minute, streams tokens through as they are generated, answers repeated deterministic
requests from a cache, spreads load over the model servers, retries on another server when one fails, and
writes a ledger from which usage and cost are reported in SQL.

It is built from six languages that each do the part they suit: the tokenizer is **Rust**, the gateway is
**Go** and links the Rust tokenizer through its C interface, the model and its server are **Python** with
PyTorch, the clients are **TypeScript** and **Java**, and the usage reports are **SQL**.

Everything in this file was measured on one machine with 2 CPU cores and no GPU. The model behind the
gateway is deliberately tiny (a 2-layer transformer over a 474-token vocabulary, trained in ten seconds on
synthetic sentences), because the subject here is the gateway and not the model. The numbers describe the
gateway's behaviour and should not be read as a statement about serving a large model.

## Results in one table

| Question | Measured answer |
|---|---|
| Does the Rust tokenizer agree with a plain reference implementation? | Identical tokens on 20,000 of 20,000 texts; 144 MB/s against 1.3 MB/s for the Python reference |
| How wrong is counting tokens as characters ÷ 4? | Over-counts by 31% on text like the training text, under-counts by 56% to 91% on everything else tried |
| What does the gateway add to a request? | 0.36 ms to the first token, 0.29 ms to the whole request (medians, 400 paired requests) |
| A token limit must be charged before the length is known. Does refunding the unused reservation matter? | With refunds 99.3% of the allowance was usable; without them 27.2% |
| Does a per-key limit protect a polite client from a greedy one? | Median latency back to the uncontended 25 ms (from 88 ms); the 95th percentile was not fixed (97 ms), because a token bucket starts full |
| What does the response cache save? | Exact matching: 91.4% of requests and 91.1% of tokens, no wrong answers |
| What does matching prompts loosely cost? | 96.7% of requests served from cache, and 11.4% of those hits returned a different text than the model gives for the prompt as typed |
| One of three servers crashes. What do clients see? | Without retry 194 of 584 requests during the outage failed; with retry 0 of 400 |
| One of three servers hangs instead. | Retry alone hides the errors and leaves a 1,036 ms 95th percentile; the circuit breaker brings it to 141 ms, least-in-flight balancing to 74 ms |
| What cannot be hidden? | The one request that was mid-stream on the failed server, in every configuration |
| One server is four times slower. | Least-in-flight: 56 requests/s. Round robin: 26 |

## Contents

1. [Technologies](#technologies)
2. [Quick start](#quick-start)
3. [How it fits together](#how-it-fits-together)
4. [The request path](#the-request-path)
5. [Findings](#findings)
6. [What did not work](#what-did-not-work)
7. [Limitations](#limitations)
8. [What was not run](#what-was-not-run)
9. [Reproducing the numbers](#reproducing-the-numbers)
10. [Layout](#layout)
11. [Testing](#testing)
12. [References](#references)

## Technologies

| Technology | Used for | Run here? |
|---|---|---|
| Rust | Byte-pair-encoding tokenizer: training, encoding, decoding, a C interface and a command-line tool | Yes, 10 tests |
| C interface (`bpetok.h`) | The boundary between the Rust library and its Go and Python callers | Yes, through both callers |
| Go | The gateway: limits, cache, balancer, circuit breaker, streaming proxy, ledger, metrics | Yes, 40 tests, also under the race detector |
| cgo | Go calling the Rust tokenizer | Yes |
| Python | Model, model server, process harness, experiments | Yes, 50 tests |
| PyTorch | The language model and its training | Yes, CPU only |
| ctypes | Python calling the Rust tokenizer | Yes |
| TypeScript on Node 22 | Streaming client with an incremental event parser | Yes, 10 tests; type-checked with `tsc` |
| Java (`java.net.http`) | Streaming client with its own JSON reader, no dependencies | Yes, 9 tests |
| SQL on DuckDB | Usage, cost, latency and timeline reports over the ledger | Yes, 7 tests |
| Server-sent events | Token streaming between model server, gateway and clients | Yes |
| Prometheus text format | `/metrics` | Yes, read back in tests; no Prometheus server was run |
| pytest, `go test`, `cargo test`, `node --test` | Test runners | Yes |
| Make and Bash | Build and demo | Yes |
| matplotlib | Figures | Yes |
| Docker | `Dockerfile` for the gateway | **Written, not built or run** |
| GitHub Actions | `.github/workflows/ci.yml` | **Written, not run** |

## Quick start

Needs a Rust toolchain, Go 1.22 or newer, Python 3.10 or newer, Node 22.18 or newer and a JDK 17 or newer.

```bash
pip install -r requirements.txt
make build            # tokenizer (Rust), gateway (Go), Java client -> build/
make model            # trains the tokenizer and the model -> artifacts/model  (about 10 seconds)
make test             # every test suite, in every language
bash scripts/demo.sh  # two model servers and the gateway; sends a few requests; prints usage from the ledger
```

Talking to the gateway:

```bash
curl -N 127.0.0.1:8080/v1/completions -H 'Authorization: Bearer team-a' \
     -d '{"prompt": "the gateway forwarded", "max_tokens": 16, "stream": true}'
```

```text
data: {"text":" a"}
data: {"text":" heartbeat"}
data: {"text":" under"}
data: {"text":" load"}
...
data: {"backend":"replica-b","cached":false,"done":true,"finish_reason":"stop","id":"cmpl-1","usage":{"prompt_tokens":3,"completion_tokens":6,"total_tokens":9}}
data: [DONE]
```

```ts
import { GatewayClient } from "./sdk/typescript/src/client.ts";
const client = new GatewayClient({ baseUrl: "http://127.0.0.1:8080", apiKey: "team-a", maxRateLimitRetries: 2 });
for await (const piece of client.stream({ prompt: "the gateway forwarded", maxTokens: 16 })) process.stdout.write(piece);
```

```java
GatewayClient client = new GatewayClient("http://127.0.0.1:8080", "team-a");
Completion c = client.stream("the gateway forwarded", 16, 0.0, System.out::print);
System.out.println(c.totalTokens() + " tokens, cached: " + c.cached());
```

The configuration file is described in [docs/configuration.md](docs/configuration.md).

## How it fits together

```text
 TypeScript client ─┐                                              ┌─ model server (Python, PyTorch)
 Java client ───────┼─►  gateway (Go)  ──── HTTP + event stream ──►├─ model server
 curl ──────────────┘      │   │                                   └─ model server
                           │   └─ cgo ─► libbpetok (Rust) ◄─ ctypes ─ every model server
                           ▼
                    ledger.ndjson ──► DuckDB ──► sql/usage.sql
```

One detail carries much of the design. The gateway must know how many tokens a prompt is *before* it
forwards the request, to decide whether the key can afford it. The model server counts the same prompt with
its tokenizer. If those two counts can differ, the ledger and the limits drift away from what the model
actually did. Here they cannot differ, because both load the same compiled Rust library and the same merges
file: the gateway through cgo, the model server through ctypes. The system tests check the two counts
against each other on every request they make.

## The request path

For `POST /v1/completions`, in order:

1. **Key.** `Authorization: Bearer <key>` must name a configured key, otherwise 401.
2. **Validation.** Non-empty prompt, `max_tokens` within the configured limit, temperature in 0..2.
3. **Request limit.** One request is taken from the key's requests-per-minute bucket, or 429 with
   `Retry-After`.
4. **Cache.** If the temperature is 0 the answer is looked up. A hit is returned at once (replayed as a
   stream if the client asked for one) and costs no tokens. Sampled requests are never cached.
5. **Token reservation.** Prompt tokens plus `max_tokens` are taken from the key's tokens-per-minute
   bucket, or 429. The completion's real length is unknown at this point; `max_tokens` is its upper bound.
6. **Generation.** A model server is chosen and its event stream is copied to the client piece by piece. If
   the attempt fails *before any token has been sent to the client*, another server is tried. After the
   first token, a retry would make the client see the beginning twice, so the failure is reported inside
   the stream instead.
7. **Refund.** The part of the reservation that was not used goes back to the bucket.
8. **Ledger.** One JSON line: key, outcome, billed tokens, server, attempts, time to first token, total time.

[docs/design.md](docs/design.md) goes through each part and the choices in it.
