"""What does the gateway add to a request? The same client calls a model server directly and through the gateway."""
import common
from llmserve import client, cluster, corpus

N = 400


def stats(values):
    return {"p50": common.percentile(values, 50), "p95": common.percentile(values, 95), "mean": sum(values) / len(values)}


def main():
    d = common.model_dir()
    prompts = corpus.prompts(N, seed=21)
    out = {"requests_per_arm": N}
    for label, delay in (("no_delay", 0.0), ("5ms_per_token", 5.0)):
        with cluster.Cluster(d, replicas=1, replica_options=[{"token_delay_ms": delay}]) as c:
            for p in prompts[:20]:                                    # warm both paths
                client.generate(c.replicas[0].url, p, max_tokens=12)
                client.complete(c.url, "test-key", p, max_tokens=12, stream=True)
            direct, via = [], []
            for i, p in enumerate(prompts):                          # alternate so drift affects both arms equally
                a = client.generate(c.replicas[0].url, p, max_tokens=12)
                b = client.complete(c.url, "test-key", p, max_tokens=12, stream=True)
                assert a.ok and b.ok and a.text == b.text
                direct.append(a)
                via.append(b)
            out[label] = {
                "direct_ttft_ms": stats([r.ttft_ms for r in direct]), "gateway_ttft_ms": stats([r.ttft_ms for r in via]),
                "direct_total_ms": stats([r.total_ms for r in direct]), "gateway_total_ms": stats([r.total_ms for r in via]),
                "added_ttft_ms_p50": common.percentile([b.ttft_ms - a.ttft_ms for a, b in zip(direct, via)], 50),
                "added_total_ms_p50": common.percentile([b.total_ms - a.total_ms for a, b in zip(direct, via)], 50),
                "tokens_per_request": sum(len(r.pieces) for r in direct) / N,
            }
    with cluster.Cluster(d, replicas=1, config={"cache": {"capacity": 1000}}) as c:
        for p in prompts:
            client.complete(c.url, "test-key", p, max_tokens=12)
        hits = [client.complete(c.url, "test-key", p, max_tokens=12) for p in prompts]
        assert all(r.final["cached"] for r in hits)
        out["cache_hit_total_ms"] = stats([r.total_ms for r in hits])
    common.save("overhead", out)


if __name__ == "__main__":
    main()
