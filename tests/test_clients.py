"""The TypeScript and Java clients against the real gateway: all three clients must see the same stream."""
import json
import shutil
import subprocess

import pytest

from conftest import ROOT
from llmserve import client, cluster

PROMPTS = ["the service returned", "the cache dropped", "Unseen WORDS 日本語"]


def run_ts(url, key, prompt):
    return subprocess.run(["node", str(ROOT / "sdk/typescript/src/cli.ts"), url, key, prompt, "12"], capture_output=True, text=True)


def run_java(url, key, prompt):
    return subprocess.run(["java", "-cp", str(ROOT / "build/java"), "gatewayclient.Cli", url, key, prompt, "12"], capture_output=True, text=True)


RUNNERS = {"typescript": ("node", run_ts), "java": ("java", run_java)}


@pytest.fixture(scope="module")
def cl(model_dir):
    with cluster.Cluster(model_dir, replicas=2, keys={"test-key": {}, "one": {"rpm": 1}}) as c:
        yield c


@pytest.mark.parametrize("language", RUNNERS)
def test_client_sees_the_same_stream_as_python(cl, language):
    binary, run = RUNNERS[language]
    if not shutil.which(binary):
        pytest.skip(f"{binary} is not installed")
    for prompt in PROMPTS:
        expected = client.complete(cl.url, "test-key", prompt, max_tokens=12, stream=True)
        out = run(cl.url, "test-key", prompt)
        assert out.returncode == 0, out.stderr
        got = json.loads(out.stdout.strip().splitlines()[-1])
        assert got["pieces"] == expected.pieces
        assert got["usage"] == expected.final["usage"] and got["cached"] is False


@pytest.mark.parametrize("language", RUNNERS)
def test_client_reports_errors(cl, language):
    binary, run = RUNNERS[language]
    if not shutil.which(binary):
        pytest.skip(f"{binary} is not installed")
    bad_key = run(cl.url, "nobody", "the service")
    assert bad_key.returncode == 1 and "unknown API key" in bad_key.stderr
    run(cl.url, "one", "the service")                         # uses the key's single request
    limited = run(cl.url, "one", "the service")
    assert limited.returncode == 1 and "rate limit" in limited.stderr
