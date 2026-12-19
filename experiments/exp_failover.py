"""What do clients see when one of three model servers fails, and which mechanism hides it?

Two kinds of failure, 6 seconds into a 20 second run, repaired at 13 seconds:
  crash   the process is killed: connections are refused immediately
  hang    the process is frozen: connections are accepted and nothing comes back

Four gateway configurations. Streaming clients throughout, so a failure after the first token cannot be retried.
"""
import threading
import time

import common
from llmserve import client, cluster, corpus

SECONDS, FAIL_AT, REPAIR_AT = 20, 6, 13
CONFIGS = {
    "no retry": {"retries": 0, "breaker_failures": 10**6, "balance": "round_robin"},
    "retry": {"retries": 2, "breaker_failures": 10**6, "balance": "round_robin"},
    "retry + breaker": {"retries": 2, "breaker_failures": 3, "breaker_cooldown_ms": 2000, "balance": "round_robin"},
    "retry + breaker + least in-flight": {"retries": 2, "breaker_failures": 3, "breaker_cooldown_ms": 2000, "balance": "least_inflight"},
}


def run(d, failure: str, config: dict) -> dict:
    prompts = corpus.prompts(500, seed=51)
    with cluster.Cluster(d, replicas=3, replica_options=[{"token_delay_ms": 5}] * 3, config={**config, "upstream_timeout_ms": 1000}) as c:
        victim = c.replicas[0]

        def chaos():
            time.sleep(FAIL_AT)
            victim.kill() if failure == "crash" else victim.freeze()
            time.sleep(REPAIR_AT - FAIL_AT)
            victim.start(wait=False) if failure == "crash" else victim.thaw()

        th = threading.Thread(target=chaos)
        th.start()
        calls = common.run_load(lambda t, i: client.complete(c.url, "test-key", prompts[(t * 131 + i) % 500], max_tokens=12, stream=True), threads=4, seconds=SECONDS)
        th.join()
        rows = c.records()
    during = [r for t, _, r in calls if FAIL_AT <= t < REPAIR_AT]
    failed = [r for _, _, r in calls if not r.ok]
    timeline = []
    for second in range(SECONDS):
        bucket = [r for t, _, r in calls if second <= t < second + 1]
        timeline.append({"second": second, "requests": len(bucket), "failed": sum(not r.ok for r in bucket),
                         "p95_ms": common.percentile([r.total_ms for r in bucket], 95) if bucket else None})
    ok_during = [r.total_ms for r in during if r.ok]
    return {
        "requests": len(calls), "failed": len(failed),
        "failed_before_first_token": sum(1 for r in failed if not r.pieces), "failed_mid_stream": sum(1 for r in failed if r.pieces),
        "requests_during_outage": len(during), "failed_during_outage": sum(not r.ok for r in during),
        "p50_ms_during_outage": common.percentile(ok_during, 50), "p95_ms_during_outage": common.percentile(ok_during, 95),
        "p95_ms_before_outage": common.percentile([r.total_ms for t, _, r in calls if t < FAIL_AT and r.ok], 95),
        "requests_that_needed_a_second_server": sum(1 for row in rows if row["attempts"] > 1),
        "served_by_victim_after_repair": sum(1 for row in rows if row["backend"] == "replica-0" and row["outcome"] == "ok" and row["ts"] >= rows[0]["ts"] + REPAIR_AT * 1000),
        "timeline": timeline,
    }


def main():
    d = common.model_dir()
    out = {"seconds": SECONDS, "fail_at": FAIL_AT, "repair_at": REPAIR_AT, "upstream_timeout_ms": 1000, "runs": {}}
    for failure in ("crash", "hang"):
        for name, config in CONFIGS.items():
            out["runs"][f"{failure} / {name}"] = run(d, failure, config)
            r = out["runs"][f"{failure} / {name}"]
            print(f"{failure:5s} {name:36s} requests {r['requests']:5d} failed {r['failed']:4d} (mid-stream {r['failed_mid_stream']}) p95 during {r['p95_ms_during_outage']:.0f} ms", flush=True)
    common.save("failover", out)


if __name__ == "__main__":
    main()
