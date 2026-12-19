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
