"""Is the Rust tokenizer correct and fast, and how wrong is the usual shortcut of estimating tokens from length?"""
import random
import time

import common
from llmserve import corpus, tokenizer


def random_text(rng):
    alphabets = ["abcdefghijklmnopqrstuvwxyz ", "the service returned a timeout \n\t", "éüñ日本語😀 ", "0123456789 .,"]
    return "".join(rng.choice(rng.choice(alphabets)) for _ in range(rng.randint(0, 80)))


def main():
    d = common.model_dir()
    tok, merges = tokenizer.Tokenizer(d / "merges.txt"), tokenizer.reference_load(d / "merges.txt")
    rng = random.Random(0)
    texts = [random_text(rng) for _ in range(10000)] + corpus.generate(10000, seed=11).splitlines(keepends=True)
    agree = sum(tok.encode(t) == tokenizer.reference_encode(merges, t.encode()) for t in texts)
    roundtrip = sum(tok.decode(tok.encode(t)) == t for t in texts)

    big = corpus.generate(60000, seed=12).encode()
    best_rust = min(_time(lambda: tok.count(big)) for _ in range(5))
    small = big[:200_000]
    best_py = min(_time(lambda: tokenizer.reference_encode(merges, small)) for _ in range(2))

    # The shortcut: tokens ~ characters / 4. Calibrated here to the corpus so it gets its best chance.
    in_domain = corpus.generate(2000, seed=13).splitlines()
    bytes_per_token = sum(len(t.encode()) for t in in_domain) / sum(tok.count(t) for t in in_domain)
    words = [w for t in in_domain for w in t.split()]
    sets = {
        "sentences like the training text": in_domain,
        "the same words, capitalised": [t.title() for t in in_domain],
        "the same words, upper case": [t.upper() for t in in_domain],
        "numbers and identifiers": [" ".join(f"req-{rng.randrange(10**6):06d}" for _ in range(6)) for _ in range(2000)],
        "another language": ["サービスがタイムアウトを返しました " * rng.randint(1, 3) for _ in range(500)],
    }
    estimates = {}
    for name, items in sets.items():
        true = [tok.count(t) for t in items]
        for label, divisor in (("calibrated", bytes_per_token), ("divide_by_4", 4.0)):
            est = [len(t) / divisor for t in items]
            estimates.setdefault(name, {})[label] = {
                "estimated_over_true": sum(est) / sum(true),
                "mean_abs_error_percent": 100 * sum(abs(e - t) for e, t in zip(est, true)) / sum(true),
            }
        estimates[name]["true_tokens_per_text"] = sum(true) / len(true)
        estimates[name]["characters_per_token"] = sum(len(t) for t in items) / sum(true)

    common.save("tokenizer", {
        "texts": len(texts), "identical_to_reference": agree, "decode_restores_text": roundtrip,
        "vocabulary": tok.vocab_size, "merges": len(merges), "corpus_bytes_per_token": bytes_per_token, "distinct_words_in_corpus": len(set(words)),
        "rust_megabytes_per_second": len(big) / best_rust / 1e6, "python_reference_megabytes_per_second": len(small) / best_py / 1e6,
        "speedup": (len(big) / best_rust) / (len(small) / best_py),
        "length_estimates": estimates,
    })


def _time(fn):
    t = time.perf_counter()
    fn()
    return time.perf_counter() - t


if __name__ == "__main__":
    main()
