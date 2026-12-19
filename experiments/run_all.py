"""Run every experiment in turn (about six minutes on two cores). Each writes one file in results/."""
import subprocess
import sys
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
for name in ("exp_tokenizer", "exp_overhead", "exp_ratelimit", "exp_cache", "exp_failover", "exp_balance"):
    print(f"== {name}", flush=True)
    subprocess.run([sys.executable, str(HERE / f"{name}.py")], check=True)
