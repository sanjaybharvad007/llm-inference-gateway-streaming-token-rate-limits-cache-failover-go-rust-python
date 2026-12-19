"""The whole thing as processes: real model servers, the real gateway binary, real HTTP."""
import json
import time
import urllib.request

import pytest

from llmserve import client, cluster, corpus, ledger

KEY = "test-key"


@pytest.fixture(scope="module")
def cl(model_dir):
    with cluster.Cluster(model_dir, replicas=2) as c:
        yield c


def test_text_through_the_gateway_equals_the_model_server(cl):
    for prompt in corpus.prompts(8, seed=1):
        direct = client.generate(cl.replicas[0].url, prompt, max_tokens=12)
        for stream in (False, True):
            via = client.complete(cl.url, KEY, prompt, max_tokens=12, stream=stream)
            assert via.ok and via.text == direct.text, prompt
            assert via.pieces == direct.pieces or not stream


def test_gateway_token_counts_equal_the_model_servers(cl, tok):
    """The gateway counts prompt tokens itself, before the request is sent; the model server counts its own."""
    for prompt in corpus.prompts(10, seed=2) + ["Unseen WORDS here", "日本語 😀"]:
        direct = client.generate(cl.replicas[0].url, prompt, max_tokens=10)
        via = client.complete(cl.url, KEY, prompt, max_tokens=10)
        assert via.final["usage"]["prompt_tokens"] == direct.final["prompt_tokens"] == tok.count(prompt)
        assert via.final["usage"]["completion_tokens"] == direct.final["completion_tokens"] == tok.count(via.text)
    by_id = {r["id"]: r for r in cl.records()}
    assert by_id[via.final["id"]]["prompt_tokens"] == tok.count("日本語 😀")


def test_streaming_delivers_tokens_before_the_response_ends(model_dir):
    with cluster.Cluster(model_dir, replica_options=[{"token_delay_ms": 30}]) as c:
        out = client.complete(c.url, KEY, "the service returned", max_tokens=8, stream=True)
        assert out.ok and len(out.pieces) >= 4
        assert out.ttft_ms < out.total_ms / 2, (out.ttft_ms, out.total_ms)


def test_both_replicas_serve_traffic(cl):
    before = len(cl.records())
    for prompt in corpus.prompts(12, seed=3):
        assert client.complete(cl.url, KEY, prompt, max_tokens=4).ok
    assert {r["backend"] for r in cl.records()[before:]} == {"replica-0", "replica-1"}


def test_unknown_key_is_refused(cl):
    out = client.complete(cl.url, "nobody", "the service", max_tokens=4)
    assert out.status == 401


def test_cache_returns_the_same_answer_and_bills_nothing(model_dir):
    with cluster.Cluster(model_dir, config={"cache": {"capacity": 100}}) as c:
        first = client.complete(c.url, KEY, "the queue accepted", max_tokens=12)
        second = client.complete(c.url, KEY, "the queue accepted", max_tokens=12, stream=True)
        assert not first.final["cached"] and second.final["cached"]
        assert second.text == first.text and second.final["usage"] == first.final["usage"]
        sampled = client.complete(c.url, KEY, "the queue accepted", max_tokens=12, temperature=1.0)
        assert not sampled.final["cached"]
        rows = c.records()
        assert [r["outcome"] for r in rows] == ["ok", "cached", "ok"]
        assert rows[1]["prompt_tokens"] == rows[1]["completion_tokens"] == 0


def test_request_limit(model_dir):
    with cluster.Cluster(model_dir, keys={"limited": {"rpm": 5}, "other": {}}) as c:
        statuses = [client.complete(c.url, "limited", "the service", max_tokens=2).status for _ in range(8)]
        assert statuses == [200] * 5 + [429] * 3
        refused = client.complete(c.url, "limited", "the service", max_tokens=2)
        assert refused.final["limit"] == "requests" and 0 < refused.final["retry_after_seconds"] <= 12
        assert int(refused.headers["Retry-After"]) >= 1
        assert client.complete(c.url, "other", "the service", max_tokens=2).ok      # another key is unaffected


def test_token_limit_counts_real_usage(model_dir, tok):
    """Reservations are refunded down to what was used, so the allowance buys real tokens, not max_tokens."""
    with cluster.Cluster(model_dir, keys={"limited": {"tpm": 100}}) as c:
        used, served = 0, 0
        for _ in range(40):
            out = client.complete(c.url, "limited", "the service returned", max_tokens=40, temperature=1.0, seed=served)
            if out.status == 429:
                assert out.final["limit"] == "tokens"
                break
            used += out.final["usage"]["total_tokens"]
            served += 1
        assert served >= 5, "without refunds only two requests reserving 43 tokens each would fit in 100"
        assert 100 - 43 < used <= 100 + 5                    # stopped when 43 could no longer be reserved; a little refills meanwhile


def test_failover_when_a_replica_is_killed(model_dir):
    with cluster.Cluster(model_dir, replicas=2, config={"breaker_failures": 2, "breaker_cooldown_ms": 300}) as c:
        assert client.complete(c.url, KEY, "the service", max_tokens=4).ok
        c.replicas[0].kill()
        results = [client.complete(c.url, KEY, p, max_tokens=4, stream=True) for p in corpus.prompts(12, seed=5)]
        assert all(r.ok for r in results), [r.error for r in results if not r.ok]
        rows = c.records()[1:]
        assert {r["backend"] for r in rows} == {"replica-1"}
        assert sum(r["attempts"] == 2 for r in rows) >= 1, "the dead replica should have been tried and retried past"
        with urllib.request.urlopen(c.url + "/health") as r:
            states = {b["name"]: b["breaker"] for b in json.load(r)["backends"]}
        assert states["replica-0"] in ("open", "half-open") and states["replica-1"] == "closed"
        c.replicas[0].start()
        time.sleep(0.4)                                       # past the cooldown: the next request to it is the trial
        for p in corpus.prompts(10, seed=6):
            assert client.complete(c.url, KEY, p, max_tokens=4).ok
        assert "replica-0" in {r["backend"] for r in c.records()[-10:]}, "a recovered replica should take traffic again"


def test_all_replicas_down(model_dir):
    with cluster.Cluster(model_dir, replicas=1, keys={"k": {"tpm": 50}}, config={"breaker_failures": 100}) as c:
        c.replicas[0].kill()
        for _ in range(5):
            out = client.complete(c.url, "k", "the service", max_tokens=30)
            assert out.status == 502
        c.replicas[0].start()
        assert client.complete(c.url, "k", "the service", max_tokens=30).ok, "failed requests must not consume the allowance"


def test_ledger_agrees_with_what_clients_saw(model_dir):
    with cluster.Cluster(model_dir, keys={"a": {}, "b": {"rpm": 3}}, config={"cache": {"capacity": 100}}) as c:
        seen = {"a": [0, 0], "b": [0, 0]}
        for i, prompt in enumerate(corpus.prompts(10, seed=7) + corpus.prompts(10, seed=7)):
            key = "ab"[i % 2]
            out = client.complete(c.url, key, prompt, max_tokens=8)
            if out.ok and not out.final["cached"]:
                seen[key][0] += out.final["usage"]["prompt_tokens"]
                seen[key][1] += out.final["usage"]["completion_tokens"]
        client.complete(c.url, "nobody", "x")
        con = ledger.connect(c.ledger)
        usage = {r["key"]: r for r in ledger.run(con, "usage_by_key")}
        for key in "ab":
            assert (usage[key]["prompt_tokens"], usage[key]["completion_tokens"]) == tuple(seen[key])
        assert usage["a"]["requests"] == 10 and usage["a"]["served_from_cache"] > 0
        assert usage["b"]["rate_limited"] == 7
        outcomes = {r["outcome"]: r["requests"] for r in ledger.run(con, "outcomes")}
        assert outcomes["unauthorized"] == 1 and sum(outcomes.values()) == 21


def test_metrics_endpoint(cl):
    client.complete(cl.url, KEY, "the service", max_tokens=2)
    with urllib.request.urlopen(cl.url + "/metrics") as r:
        text = r.read().decode()
    assert 'gateway_requests_total{outcome="ok"}' in text and "gateway_prompt_tokens_total" in text
