"""The Rust tokenizer against the plain-Python reference implementation of the same algorithm."""
import random
import subprocess

import pytest

from llmserve import corpus, tokenizer
from conftest import ROOT


def random_text(rng: random.Random) -> str:
    alphabets = ["abcdefghijklmnopqrstuvwxyz ", "the service returned a timeout \n\t", "éüñ日本語😀 ", "0123456789 .,"]
    return "".join(rng.choice(rng.choice(alphabets)) for _ in range(rng.randint(0, 60)))


def test_matches_reference_on_corpus_text(tok, merges):
    text = corpus.generate(200, seed=7)
    assert tok.encode(text) == tokenizer.reference_encode(merges, text.encode())


def test_matches_reference_on_random_text(tok, merges):
    rng = random.Random(0)
    for _ in range(500):
        text = random_text(rng)
        assert tok.encode(text) == tokenizer.reference_encode(merges, text.encode()), repr(text)


def test_matches_reference_on_arbitrary_bytes(tok, merges):
    rng = random.Random(1)
    for _ in range(200):
        data = bytes(rng.randrange(256) for _ in range(rng.randint(0, 40)))
        assert tok.encode(data) == tokenizer.reference_encode(merges, data)


def test_decode_inverts_encode(tok):
    rng = random.Random(2)
    for _ in range(300):
        text = random_text(rng)
        assert tok.decode(tok.encode(text)) == text
    data = bytes(range(256))
    assert tok.decode_bytes(tok.encode(data)) == data


def test_count_equals_encode_length(tok):
    rng = random.Random(3)
    for _ in range(200):
        text = random_text(rng)
        assert tok.count(text) == len(tok.encode(text))
    assert tok.count("") == 0 and tok.encode("") == []
