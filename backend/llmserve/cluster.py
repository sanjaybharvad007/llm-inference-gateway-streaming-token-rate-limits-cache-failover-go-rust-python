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
