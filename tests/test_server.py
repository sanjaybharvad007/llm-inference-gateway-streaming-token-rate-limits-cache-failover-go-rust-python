"""The model server on its own."""
import json
import urllib.error
import urllib.request

import pytest

from llmserve import client, cluster, model


@pytest.fixture(scope="module")
def replica(model_dir):
    with cluster.replica(model_dir) as r:
        yield r


def test_stream_ends_with_usage(replica, tok):
    out = client.generate(replica.url, "the service returned", max_tokens=12)
    assert out.ok and out.pieces
    assert out.final["prompt_tokens"] == tok.count("the service returned") == 3
    assert out.final["completion_tokens"] == tok.count(out.text) <= 12
    assert out.final["finish_reason"] in ("stop", "length")


def test_output_equals_the_model_called_directly(replica, model_dir, tok):
    net = model.TinyGPT.load(model_dir)
    out = client.generate(replica.url, "the worker logged", max_tokens=4)
    expected = tok.decode(list(net.generate(tok.encode("the worker logged"), 4)))
    assert out.text == expected


def test_stops_at_the_end_of_a_sentence(replica):
    out = client.generate(replica.url, "the service returned", max_tokens=64)
    assert out.final["finish_reason"] == "stop" and "\n" in out.pieces[-1]
    assert out.final["completion_tokens"] < 64


def test_length_limit(replica):
    out = client.generate(replica.url, "the service returned", max_tokens=2)
    assert out.final == {"done": True, "prompt_tokens": 3, "completion_tokens": 2, "finish_reason": "length"}


def test_multibyte_characters_are_never_split_across_events(replica):
    out = client.generate(replica.url, "日本語 😀 é", max_tokens=8, temperature=1.5, seed=3)
    assert out.ok
    for piece in out.pieces:
        piece.encode("utf-8")                              # would raise on a lone surrogate


def test_bad_requests(replica):
    for body in ({}, {"prompt": "x", "max_tokens": 0}, {"prompt": "x", "max_tokens": "many"}):
        req = urllib.request.Request(replica.url + "/generate", data=json.dumps(body).encode())
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req)
        assert err.value.code == 400


def test_health(replica, tok):
    with urllib.request.urlopen(replica.url + "/health") as r:
        assert json.load(r) == {"status": "ok", "name": "solo", "vocab": tok.vocab_size}


def test_injected_failures_happen_before_any_output(model_dir):
    with cluster.replica(model_dir, fail_rate=1.0) as r:
        out = client.generate(r.url, "the service", max_tokens=4)
        assert out.status == 500 and out.pieces == [] and out.error == "injected failure"
