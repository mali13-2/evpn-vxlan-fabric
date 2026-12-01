#!/usr/bin/env python3
"""Headline chart: classic STP network vs. the EVPN-VXLAN fabric (with and without BFD)."""
import csv
import statistics
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
R = ROOT / "results"
fab = list(csv.DictReader((R / "failover.csv").open()))
stp = list(csv.DictReader((R / "stp_baseline.csv").open()))


def vals(rows, **kw):
    return [int(r["outage_ms"]) for r in rows if all(r[k] == v for k, v in kw.items())]


bars = [
    ("Classic STP network\ncable cut", vals(stp), "#6b6b6b"),
    ("EVPN-VXLAN fabric\ncable cut", vals(fab, failure="link", bfd="on"), "#257de0"),
    ("Fabric, silent failure\nBGP timers only", vals(fab, failure="silent", bfd="off"), "#257de0"),
    ("Fabric, silent failure\nwith BFD", vals(fab, failure="silent", bfd="on"), "#f47230"),
]
fig, ax = plt.subplots(figsize=(9, 4.8), dpi=200)
for i, (label, v, color) in enumerate(bars):
    mean = max(statistics.mean(v), 1)
    ax.bar(i, mean, 0.6, color=color, zorder=2)
    ax.errorbar(i, mean, yerr=[[mean - max(min(v), 1)], [max(max(v), 1) - mean]], fmt="none",
                ecolor="#1f1f1f", elinewidth=1, capsize=4, zorder=3)
    text = f"{statistics.mean(v) / 1000:.1f} s" if statistics.mean(v) >= 1000 else f"{statistics.mean(v):.0f} ms"
    ax.text(i, max(max(v), 1) * 1.4, text, ha="center", fontsize=11, fontweight="bold", color="#1f1f1f")
ax.set_yscale("log")
ax.set_ylim(1, 300_000)
ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:,.0f}"))
ax.set_xticks(range(len(bars)), [b[0] for b in bars], fontsize=9)
ax.set_ylabel("Traffic outage (ms, log scale)", color="#6b6b6b")
ax.grid(axis="y", color="#e6e6e6", zorder=0)
for s in ("top", "right", "left"):
    ax.spines[s].set_visible(False)
ax.set_title("How long is traffic lost when something breaks? (mean, bars = min-max)",
             loc="left", fontsize=10)
fig.tight_layout()
fig.savefig(R / "compare.png")
print("Saved results/compare.png")
