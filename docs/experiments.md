# Experiments

All experiments start real processes: model servers with `python -m llmserve.server` and the gateway binary
from `build/`. The load generator is Python threads using `http.client`. The machine has 2 cores, shared by
everything.

## Tokenizer (`exp_tokenizer.py`)

Agreement: 10,000 random strings up to 80 characters drawn from four alphabets, plus 10,000 corpus
sentences. Speed: best of 5 on a 3 MB buffer for Rust, best of 2 on 200 kB for the Python reference.
Length estimates: five sets of texts; the "calibrated" divisor is the corpus's own bytes per token.

## Overhead (`exp_overhead.py`)

One model server. 400 prompts, each sent directly and through the gateway (streaming), alternating, after
20 warm-up requests. Repeated with a 5 ms delay per token. The "added" figures are medians of the paired
differences. Cache-hit latency: the same 400 prompts sent twice with the cache on; the second pass is timed.

## Rate limits (`exp_ratelimit.py`)

Allowance: one key with 3,000 tokens per minute, 4 clients for 30 seconds, `max_tokens` 32, temperature 1
so completions vary, 10 ms pause between a client's requests. Run with and without `reserve_only`.

Fairness: two servers with 3 ms per token. One polite client pausing 100 ms between requests and six greedy
clients, for 20 seconds; a refused greedy client waits 20 ms and tries again. Compared with the polite
client alone for 8 seconds.

## Cache (`exp_cache.py`)

3,000 requests drawn from the 100 subject-verb prompts with weights 1/rank. 15% capitalise the first
letter, 15% double the first space. The model's answer for each distinct string is fetched from a model
server directly beforehand; a hit is wrong if its text differs from that. Capacity sweep with exact
matching: 5 to 160 entries.

## Failover (`exp_failover.py`)

Three servers with 5 ms per token, 4 streaming clients, 20 seconds, upstream timeout 1 second. At 6 seconds
the first server is killed (crash) or sent SIGSTOP (hang); at 13 seconds it is restarted or sent SIGCONT.
Four configurations. "During the outage" means requests that started between 6 and 13 seconds.

A restarted server has to import PyTorch before it listens (how long was not measured), so after a crash
the outage is in effect somewhat longer than seven seconds.

## Balancing (`exp_balance.py`)

Two servers with 3 ms and 12 ms per token. 1, 2 and 4 clients for 12 seconds each, both policies.
