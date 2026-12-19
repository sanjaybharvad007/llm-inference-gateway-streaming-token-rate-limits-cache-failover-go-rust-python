"""Start model servers and a gateway as real processes: used by the system tests and the experiments."""
import contextlib
import json
import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_healthy(url: str, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url + "/health", timeout=1) as r:
                if r.status == 200:
                    return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError(f"{url} did not become healthy")


class Replica:
    """One model server process, which can be killed and started again on the same port."""

    def __init__(self, model_dir, name: str, token_delay_ms: float = 0.0, fail_rate: float = 0.0):
        self.model_dir, self.name, self.port = str(model_dir), name, free_port()
        self.token_delay_ms, self.fail_rate = token_delay_ms, fail_rate
        self.url = f"http://127.0.0.1:{self.port}"
        self.process = None

    def start(self, wait: bool = True) -> "Replica":
        env = dict(os.environ, PYTHONPATH=str(ROOT / "backend"))
        self.process = subprocess.Popen(
            [sys.executable, "-m", "llmserve.server", "--model", self.model_dir, "--port", str(self.port), "--name", self.name,
             "--token-delay-ms", str(self.token_delay_ms), "--fail-rate", str(self.fail_rate)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if wait:
            wait_healthy(self.url)
        return self

    def kill(self) -> None:
        """Crash: connections are refused from now on."""
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        self.process = None

    def freeze(self) -> None:
        """Hang: the process stops answering but its port stays open, so callers wait instead of failing fast."""
        self.process.send_signal(signal.SIGSTOP)

    def thaw(self) -> None:
        self.process.send_signal(signal.SIGCONT)


class Cluster:
    """Replicas plus a gateway in front of them."""

    def __init__(self, model_dir, replicas: int = 2, keys: dict = None, config: dict = None, replica_options: list = None):
        self.model_dir = pathlib.Path(model_dir)
        options = replica_options or [{}] * replicas
        self.replicas = [Replica(model_dir, f"replica-{i}", **opt) for i, opt in enumerate(options)]
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="llmgw-"))
        self.ledger = self.dir / "ledger.ndjson"
        self.config = {
            "listen": f"127.0.0.1:{self.port}", "merges": str(self.model_dir / "merges.txt"), "ledger": str(self.ledger),
            "backends": [{"name": r.name, "url": r.url} for r in self.replicas],
            "keys": keys or {"test-key": {}}, "cache": {"capacity": 0}, "retries": 2, **(config or {}),
        }
        self.gateway = None

    def start(self) -> "Cluster":
        binary = ROOT / "build" / "gateway"
        if not binary.exists():
            raise OSError(f"{binary} not found: run `make build` first")
        for r in self.replicas:
            r.start(wait=False)
        for r in self.replicas:
            wait_healthy(r.url)
        (self.dir / "gateway.json").write_text(json.dumps(self.config, indent=2))
        self.gateway = subprocess.Popen([str(binary), "-config", str(self.dir / "gateway.json")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_healthy(self.url)
        return self

    def stop(self) -> None:
        if self.gateway and self.gateway.poll() is None:
            self.gateway.terminate()
            try:
                self.gateway.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.gateway.kill()
        for r in self.replicas:
            r.kill()

    def __enter__(self):
        try:
            return self.start()
        except BaseException:
            self.stop()
            raise

    def __exit__(self, *exc):
        self.stop()

    def records(self) -> list:
        if not self.ledger.exists():
            return []
        return [json.loads(line) for line in self.ledger.read_text().splitlines() if line]


@contextlib.contextmanager
def replica(model_dir, **options):
    r = Replica(model_dir, "solo", **options).start()
    try:
        yield r
    finally:
        r.kill()
