"""Shared by the experiments: where things live, a load generator, percentiles."""
import json
import pathlib
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from llmserve import build  # noqa: E402

MODEL = ROOT / "artifacts" / "model"
RESULTS = ROOT / "results"


def model_dir() -> pathlib.Path:
    """The tokenizer and model every experiment uses; built on first use (about ten seconds)."""
    if not (MODEL / "model.pt").exists():
        build.build(MODEL, log=lambda *_: None)
    return MODEL


def save(name: str, data: dict) -> None:
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{name}.json").write_text(json.dumps(data, indent=2) + "\n")
    print(f"wrote results/{name}.json")


def percentile(values, q: float) -> float:
    """Linear interpolation between order statistics; q in 0..100."""
    v = sorted(values)
    if not v:
        return float("nan")
    pos = (len(v) - 1) * q / 100
    lo = int(pos)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def run_load(make_call, threads: int, seconds: float, pause: float = 0.0) -> list:
    """Call make_call(thread_index, call_index) from several threads until time is up.

    Returns (seconds since start, thread, result) for every call, ordered by start time.
    """
    out, lock, began = [], threading.Lock(), time.perf_counter()

    def worker(t: int):
        i = 0
        while (now := time.perf_counter() - began) < seconds:
            result = make_call(t, i)
            with lock:
                out.append((now, t, result))
            i += 1
            if pause:
                time.sleep(pause)

    pool = [threading.Thread(target=worker, args=(t,)) for t in range(threads)]
    for th in pool:
        th.start()
    for th in pool:
        th.join()
    return sorted(out, key=lambda r: r[0])
