# Design

## Tokenizer (Rust)

Byte-level byte-pair encoding. The 256 byte values are the first 256 tokens; every merge adds one token
made of two existing ones.

### Words

Text is split into words before merging, and a word carries its leading whitespace: `"the service"` is the
two words `"the"` and `" service"`. Merges never cross a word boundary. This keeps training fast (pairs are
counted per distinct word and weighted by how often the word occurs) and makes encoding independent per
word, which is what makes the cross-check against a simple reference implementation practical.

### Training

Repeatedly: count adjacent pairs over all words, take the most frequent, replace it everywhere with a new
token. Ties are broken by the smaller pair of ids, so training the same text twice writes the same file
byte for byte; a test checks that.

### File format

A text file: the line `bpetok 1`, then one merge per line as two token ids. A merge may only refer to
tokens that exist at that point; a file that refers forward is rejected at load.

### C interface

`tok_load`, `tok_free`, `tok_vocab_size`, `tok_count`, `tok_encode`, `tok_decode`. All take a pointer and a
length; none keeps a pointer after returning. A loaded tokenizer is immutable, so the gateway calls
`tok_count` from many goroutines without a lock.

## Gateway (Go)

### Token buckets

Each key has two buckets, requests and tokens. A bucket holds at most one minute's allowance, starts full
and refills continuously. A refused request takes nothing and is told how long until it would fit. A
request larger than the whole bucket can never fit and is told to wait a minute rather than a misleading
shorter time.

Time comes from a function passed in at construction, so the tests drive a fake clock: ten simulated
minutes of traffic run in microseconds, and the count of admitted requests is checked to within two.

### Reservation and refund

The token cost of a request is known only when it ends. The gateway reserves `prompt + max_tokens` before
forwarding and refunds `max_tokens - completion` afterwards. A failed request is refunded everything it did
not consume: if the model produced three tokens before the server died, those three stay charged.

### Cache

Least recently used, with a time to live. The key is `max_tokens` and the prompt. Only requests with
temperature 0 are looked up or stored, because only those have one right answer. A cached entry keeps the
pieces as they were streamed, so a hit can be replayed as a stream with the same piece boundaries.

A cache hit is charged one request and no tokens. That is a pricing decision, not a technical one; charging
the original token count would be a one-line change.

### Balancing

`least_inflight` picks the available server with the fewest requests in progress and rotates among equals.
`round_robin` takes turns. Both skip servers already tried for this request and servers whose breaker is
open.

### Circuit breaker

Closed, open, half-open. A run of consecutive failures opens it. After the cooldown exactly one request is
let through as a trial; success closes the breaker and failure reopens it for another cooldown. A client
that disconnects is not counted as a failure of the server.

### Streaming and retry

The gateway reads the model server's events line by line and writes each piece to the client immediately,
flushing after every one. The response status and headers go out with the first piece. That is what makes
the retry rule possible: until the first piece, the client has seen nothing, and the request can be moved
to another server without the client knowing.

### Ledger and metrics

The ledger is one JSON object per line, appended under a lock. `/metrics` exposes the same counters in the
Prometheus text format. The ledger is the record of truth; the SQL reports read only the ledger.

## Model server (Python)

A decoder-only transformer with learned position embeddings, trained with AdamW on next-token prediction.
The server is the standard library's threaded HTTP server. It holds a lock during generation so that one
replica runs one generation at a time. It decodes tokens to bytes and only emits a piece when the bytes
form complete UTF-8, so a character split across two tokens is never sent in halves.

`--token-delay-ms` and `--fail-rate` exist for the experiments.

## Clients

Both clients parse the event stream incrementally and treat a stream that ends without its final event as
an error carrying the text received so far. The TypeScript client can wait and retry on 429 using the
server's `retry_after_seconds`, up to a limit the caller sets. The Java client depends only on the JDK,
which is why it contains a small JSON reader.
