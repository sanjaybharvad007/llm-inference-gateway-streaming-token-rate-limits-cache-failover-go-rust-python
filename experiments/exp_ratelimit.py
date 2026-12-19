"""Two questions about limits.

1. A tokens-per-minute limit has to be enforced before the completion's length is known. Reserving max_tokens
   is safe; how much of the allowance does it waste if the unused part is not given back?
2. Does a per-key limit protect a polite client from a greedy one sharing the same model servers?
"""
import common
from llmserve import client, cluster, corpus, ledger

SECONDS = 30
TPM = 3000
MAX_TOKENS = 32


def allowance_run(d, reserve_only: bool) -> dict:
    prompts = corpus.prompts(500, seed=31)
    with cluster.Cluster(d, replicas=2, keys={"k": {"tpm": TPM}}, config={"reserve_only": reserve_only}) as c:
        calls = common.run_load(lambda t, i: client.complete(c.url, "k", prompts[(t * 131 + i) % 500], max_tokens=MAX_TOKENS, temperature=1.0, seed=t * 10007 + i),
                                threads=4, seconds=SECONDS, pause=0.01)
        served = [r for _, _, r in calls if r.ok]
        refused = [r for _, _, r in calls if r.status == 429]
        used = sum(r.final["usage"]["total_tokens"] for r in served)
        peak = ledger.run(ledger.connect(c.ledger), "peak_tokens_per_minute")[0]["peak_tokens_in_60s"]
    allowance = TPM * (1 + SECONDS / 60)                      # a full bucket at the start plus the refill during the run
    return {"served": len(served), "refused": len(refused), "tokens_used": used, "allowance": allowance, "utilisation": used / allowance,
            "tokens_per_served_request": used / len(served), "reserved_per_request": sum(r.final["usage"]["prompt_tokens"] for r in served) / len(served) + MAX_TOKENS,
            "peak_tokens_in_60s_from_ledger": peak, "other_failures": len(calls) - len(served) - len(refused)}


def fairness_run(d, greedy_tpm: float) -> dict:
    prompts = corpus.prompts(500, seed=32)
    keys = {"greedy": {"tpm": greedy_tpm} if greedy_tpm else {}, "polite": {}}
    with cluster.Cluster(d, replicas=2, keys=keys, replica_options=[{"token_delay_ms": 3}] * 2) as c:
        def call(t, i):
            key = "polite" if t == 0 else "greedy"
            r = client.complete(c.url, key, prompts[(t * 131 + i) % 500], max_tokens=16)
            if key == "greedy" and r.status == 429:
                __import__("time").sleep(0.02)                # a refused greedy client tries again almost at once
            elif key == "polite":
                __import__("time").sleep(0.1)
            return key, r
        calls = [r for _, _, r in common.run_load(call, threads=7, seconds=20)]
    polite = [r.total_ms for k, r in calls if k == "polite" and r.ok]
    greedy = [r for k, r in calls if k == "greedy"]
    return {"greedy_tokens_per_minute_limit": greedy_tpm or None, "polite_requests": len(polite),
            "polite_failures": sum(1 for k, r in calls if k == "polite" and not r.ok),
            "polite_p50_ms": common.percentile(polite, 50), "polite_p95_ms": common.percentile(polite, 95),
            "greedy_served": sum(r.ok for r in greedy), "greedy_refused": sum(r.status == 429 for r in greedy)}


def main():
    d = common.model_dir()
    common.save("ratelimit", {
        "seconds": SECONDS, "tokens_per_minute": TPM, "max_tokens": MAX_TOKENS,
        "refund_unused": allowance_run(d, reserve_only=False), "reserve_only": allowance_run(d, reserve_only=True),
        "fairness": {"alone": fairness_alone(d), "no_limits": fairness_run(d, 0), "greedy_limited": fairness_run(d, 6000)},
    })


def fairness_alone(d) -> dict:
    """The polite client with nobody else on the system: the latency it should get."""
    prompts = corpus.prompts(500, seed=32)
    with cluster.Cluster(d, replicas=2, keys={"polite": {}}, replica_options=[{"token_delay_ms": 3}] * 2) as c:
        calls = common.run_load(lambda t, i: client.complete(c.url, "polite", prompts[i % 500], max_tokens=16), threads=1, seconds=8, pause=0.1)
    ms = [r.total_ms for _, _, r in calls if r.ok]
    return {"polite_requests": len(ms), "polite_p50_ms": common.percentile(ms, 50), "polite_p95_ms": common.percentile(ms, 95)}


if __name__ == "__main__":
    main()
