"""One of two model servers is four times slower than the other. Which balancing policy notices?"""
import common
from llmserve import client, cluster, corpus


def run(d, policy: str, threads: int) -> dict:
    prompts = corpus.prompts(500, seed=61)
    with cluster.Cluster(d, replicas=2, replica_options=[{"token_delay_ms": 3}, {"token_delay_ms": 12}], config={"balance": policy}) as c:
        calls = common.run_load(lambda t, i: client.complete(c.url, "test-key", prompts[(t * 131 + i) % 500], max_tokens=12), threads=threads, seconds=12)
        rows = [r for r in c.records() if r["outcome"] == "ok"]
    ms = [r.total_ms for _, _, r in calls if r.ok]
    return {"policy": policy, "clients": threads, "requests": len(ms), "requests_per_second": len(ms) / 12, "mean_ms": sum(ms) / len(ms), "p50_ms": common.percentile(ms, 50), "p95_ms": common.percentile(ms, 95),
            "share_to_slow_replica": sum(r["backend"] == "replica-1" for r in rows) / len(rows)}


def main():
    d = common.model_dir()
    runs = [run(d, policy, threads) for threads in (1, 2, 4) for policy in ("round_robin", "least_inflight")]
    for r in runs:
        print({k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items()}, flush=True)
    common.save("balance", {"fast_token_delay_ms": 3, "slow_token_delay_ms": 12, "runs": runs})


if __name__ == "__main__":
    main()
