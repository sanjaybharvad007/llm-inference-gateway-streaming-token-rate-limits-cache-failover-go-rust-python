"""Build everything a model server needs into one directory: corpus, tokenizer merges, trained model.

    python -m llmserve.build artifacts/model
"""
import pathlib
import subprocess
import sys

from . import corpus, model, tokenizer

ROOT = pathlib.Path(__file__).resolve().parents[2]


def build(directory, merges: int = 300, steps: int = 400, sentences: int = 8000, seed: int = 0, log=print) -> dict:
    d = pathlib.Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    text = corpus.generate(sentences, seed)
    (d / "corpus.txt").write_text(text)
    binary = ROOT / "build" / "bpetok"
    if not binary.exists():
        raise OSError(f"{binary} not found: run `make build` first")
    out = subprocess.run([str(binary), "train", str(d / "corpus.txt"), "-n", str(merges), "-o", str(d / "merges.txt")], capture_output=True, text=True, check=True)
    log(out.stdout.strip())
    tok = tokenizer.Tokenizer(d / "merges.txt")
    ids = tok.encode(text)
    net = model.TinyGPT(tok.vocab_size)
    loss = model.train(net, ids, steps=steps, seed=seed, log=log)
    net.save(d)
    return {"directory": str(d), "vocab": tok.vocab_size, "corpus_bytes": len(text), "corpus_tokens": len(ids), "bytes_per_token": len(text) / len(ids), "final_loss": loss}


if __name__ == "__main__":
    print(build(sys.argv[1] if len(sys.argv) > 1 else "artifacts/model"))
