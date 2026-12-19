"""How much does the response cache save, and what does matching prompts loosely cost in wrong answers?

The workload: 100 distinct prompts requested with a skewed (Zipf) popularity, and typed sloppily - some
requests capitalise the first letter or double a space. The exact cache treats those as different prompts.
The normalising cache folds them together, and the model does not: it gives a different completion for
"The service returned" than for "the service returned". A normalised hit is "wrong" when the text it
returns differs from what the model returns for the prompt exactly as typed.
"""
import random

import common
from llmserve import client, cluster, corpus

REQUESTS = 3000


def workload(seed: int = 41) -> list:
    rng = random.Random(seed)
    base = sorted(set(corpus.prompts(2000, seed=seed)))            # all 100 subject-verb pairs
    rng.shuffle(base)
    weights = [1 / (rank + 1) for rank in range(len(base))]
    out = []
    for prompt in rng.choices(base, weights, k=REQUESTS):
        roll = rng.random()
        if roll < 0.15:
            prompt = prompt[0].upper() + prompt[1:]
        elif roll < 0.30:
            prompt = prompt.replace(" ", "  ", 1)
        out.append(prompt)
    return out


def main():
    d = common.model_dir()
    prompts = workload()
    with cluster.replica(d) as r:                                   # what the model says for each prompt as typed
        truth = {p: client.generate(r.url, p, max_tokens=12).text for p in sorted(set(prompts))}
    out = {"requests": REQUESTS, "distinct_prompts_as_typed": len(truth), "distinct_after_normalising": len({" ".join(p.lower().split()) for p in truth}), "modes": {}, "capacity_sweep": []}
    for mode, normalise in (("no_cache", None), ("exact", False), ("normalised", True)):
        cache = {"capacity": 0} if normalise is None else {"capacity": 1000, "normalise": normalise}
        with cluster.Cluster(d, replicas=1, config={"cache": cache}) as c:
            results = [client.complete(c.url, "test-key", p, max_tokens=12) for p in prompts]
            assert all(x.ok for x in results)
            hits = [(p, x) for p, x in zip(prompts, results) if x.final["cached"]]
            wrong = [(p, x) for p, x in hits if x.text != truth[p]]
            billed = sum(row["prompt_tokens"] + row["completion_tokens"] for row in c.records())
            out["modes"][mode] = {"hit_rate": len(hits) / REQUESTS, "wrong_hits": len(wrong), "wrong_per_hit": len(wrong) / max(1, len(hits)),
                                  "wrong_per_request": len(wrong) / REQUESTS, "tokens_billed": billed,
                                  "mean_ms": sum(x.total_ms for x in results) / REQUESTS,
                                  "wrong_among_misses": sum(1 for p, x in zip(prompts, results) if not x.final["cached"] and x.text != truth[p])}
    for capacity in (5, 10, 20, 40, 80, 160):
        with cluster.Cluster(d, replicas=1, config={"cache": {"capacity": capacity}}) as c:
            results = [client.complete(c.url, "test-key", p, max_tokens=12) for p in prompts]
            out["capacity_sweep"].append({"capacity": capacity, "hit_rate": sum(x.final["cached"] for x in results) / REQUESTS})
    base = out["modes"]["no_cache"]["tokens_billed"]
    for mode in out["modes"].values():
        mode["tokens_saved_fraction"] = 1 - mode["tokens_billed"] / base
    common.save("cache", out)


if __name__ == "__main__":
    main()
