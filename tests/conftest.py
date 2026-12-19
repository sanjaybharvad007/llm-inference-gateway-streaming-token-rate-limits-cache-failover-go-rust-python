import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


@pytest.fixture(scope="session")
def model_dir(tmp_path_factory):
    """A tokenizer and a briefly trained model, built once for the whole test run."""
    from llmserve import build
    if not (ROOT / "build" / "gateway").exists():
        pytest.exit("build/ is missing: run `make build` before the tests", returncode=2)
    d = tmp_path_factory.mktemp("model")
    build.build(d, steps=150, log=lambda *_: None)
    return d


@pytest.fixture(scope="session")
def tok(model_dir):
    from llmserve import tokenizer
    return tokenizer.Tokenizer(model_dir / "merges.txt")


@pytest.fixture(scope="session")
def merges(model_dir):
    from llmserve import tokenizer
    return tokenizer.reference_load(model_dir / "merges.txt")
