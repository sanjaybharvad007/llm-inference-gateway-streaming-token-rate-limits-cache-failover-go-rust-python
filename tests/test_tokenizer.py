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


def test_trained_words_are_single_tokens(tok):
    assert tok.count("the service returned") == 3
    assert tok.count("zqzq") == 4                          # unseen text falls back towards bytes


def test_token_boundaries_never_cross_words(tok):
    """Encoding a text gives the same tokens as encoding its words one by one."""
    text = "the gateway forwarded a request   to shard 5 ."
    pieces = [w.decode() for w in tokenizer.reference_words(text.encode())]
    assert "".join(pieces) == text
    assert tok.encode(text) == [t for p in pieces for t in tok.encode(p)]


def test_vocabulary_size_is_bytes_plus_merges(tok, merges):
    assert tok.vocab_size == 256 + len(merges)


def test_decode_rejects_unknown_ids(tok):
    with pytest.raises(ValueError):
        tok.decode([tok.vocab_size])


def test_loading_a_bad_file_fails(tmp_path):
    with pytest.raises(ValueError):
        tokenizer.Tokenizer(tmp_path / "absent.txt")
    bad = tmp_path / "bad.txt"
    bad.write_text("not a merges file\n1 2\n")
    with pytest.raises(ValueError):
        tokenizer.Tokenizer(bad)
    forward = tmp_path / "forward.txt"
    forward.write_text("bpetok 1\n97 300\n")               # refers to a token that does not exist yet
    with pytest.raises(ValueError):
        tokenizer.Tokenizer(forward)


def test_training_is_deterministic(tmp_path):
    (tmp_path / "c.txt").write_text(corpus.generate(300, seed=3))
    out = []
    for name in ("a.txt", "b.txt"):
        subprocess.run([str(ROOT / "build" / "bpetok"), "train", str(tmp_path / "c.txt"), "-n", "80", "-o", str(tmp_path / name)], check=True, capture_output=True)
        out.append((tmp_path / name).read_text())
    assert out[0] == out[1] and out[0].startswith("bpetok 1\n")


def test_cli_count_matches_library(tok, model_dir):
    text = "the scheduler dropped a batch under load ."
    out = subprocess.run([str(ROOT / "build" / "bpetok"), "count", str(model_dir / "merges.txt")], input=text, capture_output=True, text=True, check=True)
    assert int(out.stdout.strip()) == tok.count(text)
