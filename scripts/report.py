"""Draw the figures in results/figures from the JSON files the experiments wrote."""
import json
import pathlib

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = pathlib.Path(__file__).resolve().parents[1]
RES, FIG = ROOT / "results", ROOT / "results" / "figures"
BLUE, ORANGE, AQUA, YELLOW = "#257de0", "#f47230", "#00b894", "#f2a600"
INK, MUTED, GRID, REF = "#191919", "#666666", "#e6e6e6", "#9a9a9a"

plt.rcParams.update({"font.size": 10, "axes.edgecolor": GRID, "axes.labelcolor": MUTED, "xtick.color": MUTED, "ytick.color": MUTED,
                     "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": GRID, "axes.axisbelow": True,
                     "axes.titlesize": 11, "axes.titleweight": "bold", "axes.titlecolor": INK, "axes.titlelocation": "left", "legend.frameon": False})


def load(name):
    return json.loads((RES / f"{name}.json").read_text())


def save(fig, name):
    FIG.mkdir(parents=True, exist_ok=True)
    fig.savefig(FIG / name, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"wrote results/figures/{name}")


def token_estimates():
    est = load("tokenizer")["length_estimates"]
    names = list(est)
    fig, ax = plt.subplots(figsize=(7.6, 3.4))
    y = range(len(names))
    for offset, key, colour, label in ((-0.19, "calibrated", BLUE, "characters / 5.2 (fitted to the training text)"), (0.19, "divide_by_4", ORANGE, "characters / 4")):
        values = [est[n][key]["estimated_over_true"] for n in names]
        ax.barh([i + offset for i in y], values, height=0.34, color=colour, label=label)
        for i, v in zip(y, values):
            ax.text(v + 0.02, i + offset, f"{v:.2f}", va="center", fontsize=8.5, color=INK)
    ax.axvline(1, color=REF, lw=1)
    ax.text(1.012, 2.0, "exact", color=MUTED, fontsize=8.5, va="center")
    ax.set_yticks(list(y), names)
    ax.invert_yaxis()
    ax.set_xlim(0, 1.55)
    ax.set_xlabel("estimated tokens / true tokens")
    ax.set_title("Estimating tokens from length undercounts everything unlike the training text")
    ax.grid(axis="y", visible=False)
    ax.legend(loc="lower right", fontsize=8.5)
    save(fig, "token_estimates.png")


def cache_capacity():
    c = load("cache")
    sweep = c["capacity_sweep"]
    fig, ax = plt.subplots(figsize=(6.4, 3.4))
    ax.plot([s["capacity"] for s in sweep], [100 * s["hit_rate"] for s in sweep], color=BLUE, lw=2, marker="o", ms=6)
    for s in sweep:
        ax.annotate(f"{100 * s['hit_rate']:.0f}%", (s["capacity"], 100 * s["hit_rate"]), textcoords="offset points", xytext=(0, 8), ha="center", fontsize=8.5, color=INK)
    ax.set_xscale("log", base=2)
    ax.set_xticks([s["capacity"] for s in sweep], [str(s["capacity"]) for s in sweep])
    ax.set_ylim(0, 100)
    ax.set_xlabel(f"cache capacity (entries); the workload has {c['distinct_prompts_as_typed']} distinct prompts")
    ax.set_ylabel("requests served from cache (%)")
    ax.set_title("Exact-match cache: hit rate against capacity")
    save(fig, "cache_capacity.png")


def failover_timeline():
    f = load("failover")
    names = ["no retry", "retry", "retry + breaker", "retry + breaker + least in-flight"]
    colours = [BLUE, ORANGE, AQUA, YELLOW]
    fig, axes = plt.subplots(1, 2, figsize=(10.4, 3.6), sharey=True)
    for ax, failure in zip(axes, ("crash", "hang")):
        ax.axvspan(f["fail_at"], f["repair_at"], color="#f4f4f4", zorder=0)
        ax.text((f["fail_at"] + f["repair_at"]) / 2, 1750, "one of three servers down", ha="center", fontsize=8.5, color=MUTED)
        for name, colour in zip(names, colours):
            tl = f["runs"][f"{failure} / {name}"]["timeline"]
            ax.plot([t["second"] + 0.5 for t in tl], [t["p95_ms"] for t in tl], color=colour, lw=2, label=name)
        ax.set_yscale("log")
        ax.set_ylim(20, 2500)
        ax.set_xlim(0, f["seconds"])
        ax.set_xlabel("seconds")
        ax.set_title(f"{failure.capitalize()}: p95 latency of each second")
    axes[0].set_ylabel("milliseconds (log scale)")
    axes[1].legend(loc="lower center", bbox_to_anchor=(-0.05, -0.42), ncol=4, fontsize=8.5)
    save(fig, "failover_timeline.png")


def balance():
    b = load("balance")["runs"]
    clients = sorted({r["clients"] for r in b})
    fig, ax = plt.subplots(figsize=(6.4, 3.4))
    for offset, policy, colour, label in ((-0.19, "round_robin", BLUE, "round robin"), (0.19, "least_inflight", ORANGE, "least in-flight")):
        values = [next(r["requests_per_second"] for r in b if r["clients"] == c and r["policy"] == policy) for c in clients]
        ax.bar([i + offset for i in range(len(clients))], values, width=0.34, color=colour, label=label)
        for i, v in enumerate(values):
            ax.text(i + offset, v + 1, f"{v:.0f}", ha="center", fontsize=8.5, color=INK)
    ax.set_xticks(range(len(clients)), [f"{c} client{'s' if c > 1 else ''}" for c in clients])
    ax.set_ylim(0, 66)
    ax.set_ylabel("requests per second")
    ax.set_title("One fast and one four-times-slower server: throughput by policy")
    ax.grid(axis="x", visible=False)
    ax.legend(loc="upper left", fontsize=8.5)
    save(fig, "balance.png")


if __name__ == "__main__":
    token_estimates()
    cache_capacity()
    failover_timeline()
    balance()
