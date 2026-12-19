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

## Findings

### 1. The tokenizer is exact and about 110 times faster than the reference

The Rust tokenizer and a short Python implementation of the same algorithm were given 10,000 random
strings (ASCII, accented letters, Japanese, emoji, digits) and 10,000 corpus sentences.

| | |
|---|---|
| Texts with identical token ids | 20,000 of 20,000 |
| Texts restored exactly by decoding | 20,000 of 20,000 |
| Rust, counting tokens | 144 MB/s |
| Python reference | 1.3 MB/s |

The Rust number is the call through ctypes on one 3 MB buffer, so it includes no per-call overhead worth
mentioning; on short prompts the call overhead dominates and the figure does not apply.

### 2. Estimating tokens from length is wrong in the direction that hurts

A common shortcut is to bill or limit by `characters / 4`. The table compares that, and a divisor fitted to
this corpus (5.2 characters per token), with the true count.

![Estimated over true token counts](results/figures/token_estimates.png)

| Text | True tokens per text | characters ÷ 5.2 | characters ÷ 4 |
|---|---|---|---|
| Sentences like the training text | 8.7 | 1.00 | 1.31 |
| The same words, capitalised | 25.9 | 0.34 | 0.44 |
| The same words, upper case | 43.1 | 0.20 | 0.26 |
| Numbers and identifiers | 54.4 | 0.23 | 0.30 |
| Another language (Japanese) | 105.1 | 0.07 | 0.09 |

Values are estimated tokens divided by true tokens. Any text the tokenizer was not trained on falls apart
into small pieces, so a length-based estimate under-counts it by a factor of two to fourteen. Those are
exactly the requests that cost the model the most work. The size of the effect is exaggerated here: this
tokenizer has 218 merges learned from 64 distinct words, while a production tokenizer has tens of thousands
of merges and degrades far more gently. The direction is general; the factors are not.

### 3. The gateway adds a third of a millisecond

The same Python client sent each of 400 prompts directly to a model server and through the gateway, in
alternation.

| | Direct | Through the gateway | Median added |
|---|---|---|---|
| Time to first token, no artificial delay | 1.40 ms | 1.81 ms | 0.36 ms |
| Whole request, no artificial delay | 4.53 ms | 4.85 ms | 0.29 ms |
| Time to first token, 5 ms per token | 6.40 ms | 6.90 ms | 0.49 ms |
| Whole request, 5 ms per token | 35.10 ms | 35.42 ms | 0.44 ms |
| Cache hit, whole request | | 0.19 ms | |

Medians. Both arms run on the same two cores as the model server and the client, so this is an upper-ish
estimate of the gateway's own cost and a poor estimate of anything involving a network.

### 4. Reserving `max_tokens` without a refund wastes three quarters of the allowance

A key with 3,000 tokens per minute was hammered by four clients for 30 seconds, each request asking for up
to 32 tokens. Completions here end at the end of a sentence, so they used 9.7 tokens on average while 35
were reserved.

| | Requests served | Tokens used | Allowance in 30 s | Used |
|---|---|---|---|---|
| Reserve, then refund the unused part | 461 | 4,469 | 4,500 | 99.3% |
| Reserve only | 128 | 1,226 | 4,500 | 27.2% |

The allowance is the full bucket at the start (3,000) plus the refill over 30 seconds (1,500). Neither
variant ever exceeded it; the busiest 60-second window in the ledger, computed in SQL, was 4,469 tokens.
That window also shows the other property of a token bucket: a key can spend up to twice its per-minute
figure in its first minute.

### 5. Per-key limits protect the median and not the tail

A polite client (one request every 100 ms) shared two model servers with six greedy clients sending as fast
as they could.

| | Polite client median | Polite client 95th percentile |
|---|---|---|
| Alone on the system | 26.0 ms | 28.0 ms |
| With the greedy clients, no limits | 88.1 ms | 99.1 ms |
| Greedy key limited to 6,000 tokens per minute | 25.3 ms | 97.0 ms |

The limit restored the median completely. The 95th percentile hardly moved, because the greedy key's
bucket starts full: for the first seconds of the 20-second run it was entitled to its whole burst, and the
polite client queued behind it just as before. A limit bounds the average rate; it says nothing about the
first burst. Fixing the tail needs something this gateway does not have, such as a cap on concurrent
requests per key.

### 6. The exact cache saves 91% of tokens; the loose one buys 5 more points with wrong answers

The workload is 3,000 requests over 100 prompts with a skewed popularity, typed sloppily: 15% capitalise
the first letter and 15% double a space, giving 259 distinct strings.

| Cache | Requests served from cache | Tokens saved | Hits that returned a different text than the model would | Mean latency |
|---|---|---|---|---|
| None | 0% | 0% | | 5.34 ms |
| Exact match | 91.4% | 91.1% | 0 | 0.69 ms |
| Case and spacing ignored | 96.7% | 96.7% | 332 (11.4% of hits) | 0.40 ms |

The model does not treat `The service returned` and `the service returned` as the same prompt, so folding
them together returns, one time in nine, a completion the model would not have produced. Whether that
matters depends on the application; the point is that it is measurable and was not zero. The 91% is a
property of this workload (few prompts, heavily repeated) and would be far lower on real traffic.

![Cache hit rate against capacity](results/figures/cache_capacity.png)

With room for 40 of the 259 distinct prompts the exact cache still served 54% of requests, because the
popular prompts are the ones that stay in a least-recently-used cache.

### 7. Retry hides a crash; it takes a breaker to hide a hang

Three model servers, four streaming clients, 20 seconds. At 6 seconds one server fails; at 13 it comes
back. A crash refuses connections at once. A hang accepts them and never answers, so each attempt waits for
the 1-second upstream timeout.

![p95 latency per second during a failure](results/figures/failover_timeline.png)

| Failure | Configuration | Requests during outage | Failed | Median | 95th percentile |
|---|---|---|---|---|---|
| Crash | No retry | 584 | 194 | 71 ms | 88 ms |
| Crash | Retry | 400 | 0 | 70 ms | 73 ms |
| Crash | Retry + breaker (round robin) | 308 | 0 | 104 ms | 140 ms |
| Crash | Retry + breaker + least in-flight | 399 | 0 | 70 ms | 74 ms |
| Hang | No retry | 78 | 22 | 37 ms | 764 ms |
| Hang | Retry | 75 | 0 | 36 ms | 1,036 ms |
| Hang | Retry + breaker (round robin) | 266 | 0 | 103 ms | 141 ms |
| Hang | Retry + breaker + least in-flight | 388 | 0 | 71 ms | 74 ms |

Three things in this table:

- **For a crash, retry is the whole answer.** A refused connection costs microseconds, so trying the dead
  server first on a third of requests is invisible. The breaker adds nothing here.
- **For a hang, retry makes every third request take a second.** No request fails, and throughput drops by
  a factor of five (75 requests in 7 seconds against 400), because the clients spend their time waiting for
  timeouts. The breaker stops sending requests to the hung server after three failures and probes it with
  one request every 2 seconds.
- **The breaker with round robin is slower than it should be.** A round robin that skips an unavailable
  server gives its turn to the next one in line, which then receives two thirds of the traffic while the
  third server receives one third. With servers that handle one generation at a time, that imbalance is a
  queue. Least-in-flight spreads the two survivors evenly. This is pinned down as a unit test
  (`TestRoundRobinSkipDoublesTheNextBackendsShare`) so that the behaviour is documented, not hidden.

In all eight runs exactly one request failed that no configuration could save: the one whose stream was in
progress on the server at the moment it failed. Its client had already received tokens.

### 8. Least-in-flight finds a slow server without being told

Two servers, one four times slower per token (12 ms against 3 ms).

![Throughput by balancing policy](results/figures/balance.png)

| Clients | Policy | Requests/s | Mean latency | Share sent to the slow server |
|---|---|---|---|---|
| 1 | Round robin | 19.8 | 50.5 ms | 50% |
| 1 | Least in-flight | 19.5 | 51.3 ms | 50% |
| 2 | Round robin | 25.8 | 77.9 ms | 50% |
| 2 | Least in-flight | 56.1 | 35.7 ms | 20% |
| 4 | Round robin | 26.0 | 155.2 ms | 50% |
| 4 | Least in-flight | 55.6 | 72.2 ms | 20% |

With one client there is never a request in flight when the next is placed, so the policy has no signal and
behaves like round robin. With two or more it more than doubles throughput. Round robin is stuck at the
rate at which the slow server can serve its half.

## What did not work

- **Normalised cache keys as a default.** The first design folded case and spacing always, since the hit
  rate is higher. Measuring the answers against the model showed the 11% wrong-hit rate above, and
  normalisation became an option that is off unless configured.
- **Charging `max_tokens` and leaving it at that.** It is the simplest safe rule and it was the first
  implementation. Finding 4 is the measurement that replaced it. The switch (`reserve_only`) is still in
  the configuration so the experiment can be repeated.
- **Round robin with a breaker.** Expected to be as good as least-in-flight once the bad server is
  excluded; its median during an outage is about half again as high (104 ms against 70 ms) for the reason given in finding 7. It was left as it is and
  documented, and least-in-flight is the default.
- **Retrying a failed stream.** An early version retried any failed attempt. For a streaming client that
  repeats the tokens already delivered. The rule is now: retry only while nothing has been sent. For
  non-streaming requests nothing is sent until the end, so they can still be retried after partial output,
  and a test covers each case.
- **A token limit as protection for other tenants.** It is in finding 5: it protects the median only.
- **The first rate-limit test.** It assumed a two-letter prompt is one token; unseen text is one token per
  byte. The gateway was right and the test's arithmetic was wrong.

## Limitations

- **The model is a toy.** 474 tokens, 2 layers, trained on 64 distinct words. Latencies of a few
  milliseconds per request say nothing about real inference. Experiments that need realistic timing add an
  artificial delay per token and say so.
- **One machine, two cores.** Clients, gateway and model servers compete for the same CPUs. There is no
  network between them. All latency numbers include that contention.
- **Model servers handle one generation at a time**, behind a lock, to stand in for one accelerator. There
  is no batching of concurrent requests, which is where a real inference server gets its throughput.
- **Limits and cache live in one gateway process.** Running two gateways would give each key twice its
  allowance and two separate caches. Sharing that state (for example in Redis) is not implemented.
- **State is lost on restart.** Buckets refill to full, the cache is empty, breakers are closed.
- **The upstream timeout covers the whole request**, not the gap between tokens. That is fine for
  completions of a few milliseconds and wrong for long generations; a per-token idle timeout would be the
  proper fix.
- **Each experiment was run once.** No confidence intervals. Differences of a few percent between rows
  should not be read as real; the findings above rest on differences of a factor of two or more.
- **Completions can end one token past the sentence.** Tokens begin with their leading whitespace, so the
  token that contains the newline also contains the next word (`"\nthe"`). The server stops after it.
- **No TLS, no key storage.** Keys are plain strings in the configuration file.
- **The "wrong hit" measure compares text**, so it counts any difference, however slight.
- **The Java and TypeScript clients have no connection pooling options or timeouts beyond the defaults.**

## What was not run

- No GPU. The model trains and serves on CPU.
- Docker: the `Dockerfile` was written and never built.
- GitHub Actions: the workflow was written and never executed.
- macOS and Windows. The Makefile switches the library extension to `.dylib` on macOS; that branch has not
  been exercised.
- A real Prometheus server scraping `/metrics`.
- More than three model servers, more than seven concurrent clients, runs longer than 30 seconds.
- Any real language model, and any real traffic.
- The TypeScript command-line program is run by the tests but not type-checked (it needs `@types/node`);
  the client library is type-checked.

## Reproducing the numbers

```bash
make build
python experiments/run_all.py     # about six minutes; writes results/*.json
python scripts/report.py          # redraws results/figures/*.png
```

| File | Experiment | Finding |
|---|---|---|
| `results/tokenizer.json` | `experiments/exp_tokenizer.py` | 1, 2 |
| `results/overhead.json` | `experiments/exp_overhead.py` | 3 |
| `results/ratelimit.json` | `experiments/exp_ratelimit.py` | 4, 5 |
| `results/cache.json` | `experiments/exp_cache.py` | 6 |
| `results/failover.json` | `experiments/exp_failover.py` | 7 |
| `results/balance.json` | `experiments/exp_balance.py` | 8 |

The tokenizer, the model's training and greedy generation are deterministic. Everything involving time
(latency, throughput, which request happens to be in flight when a server dies) varies from run to run.
[docs/experiments.md](docs/experiments.md) describes each experiment's setup.

## Layout

```text
tokenizer/          Rust: BPE tokenizer, C interface (bpetok.h), command-line tool
gateway/            Go: limiter, cache, balancer and breaker, proxy, main; tests beside each file
backend/llmserve/   Python: corpus, tokenizer binding and reference, model, server, process harness, client, ledger
sdk/typescript/     TypeScript client and tests
sdk/java/           Java client, JSON reader, test program
sql/                schema.sql, usage.sql (six named reports)
tests/              pytest: tokenizer, model, server, whole system, clients, SQL
experiments/        one script per experiment
scripts/            report.py (figures), demo.sh
results/            JSON written by the experiments, figures
docs/               design, configuration, experiments
```

## Testing

`make test` runs all of it.

| Suite | Tests | What it covers |
|---|---|---|
| Rust (`cargo test`) | 10 | Training determinism, encode and decode round trips, file format, word splitting |
| Go (`go test`) | 40 | Buckets with a fake clock, cache eviction and expiry, breaker states, balancing, and the proxy against fake model servers that fail in four ways |
| TypeScript (`node --test`) | 10 | Event parser split at every byte position, streaming, error and rate-limit handling |
| Java (main-based) | 9 | JSON reader, streaming, errors, against the JDK's built-in HTTP server |
| Python (`pytest`) | 50 | Tokenizer against the reference, model, server, the whole system as real processes, all three clients against the real gateway, SQL reports |
| **Total** | **119** | |

The Go suite also passes under `go test -race`.

## References

- Sennrich, Haddow, Birch. *Neural Machine Translation of Rare Words with Subword Units.* 2016. Byte-pair encoding.
- Vaswani et al. *Attention Is All You Need.* 2017.
- Nygard. *Release It!* 2007. The circuit breaker pattern.
- Mitzenmacher. *The Power of Two Choices in Randomized Load Balancing.* 2001. Why load-aware placement beats blind placement.
- WHATWG HTML Standard, *Server-sent events*.
- Prometheus, *Exposition formats*.

## License

MIT
