#!/usr/bin/env python3
"""Spanning Tree baseline: the same "cable cut" test on a classic STP network.

Cuts the active sw1-sw2 link while h1 pings h2 at 100/s. STP must then move
the blocked sw2-sw3 port through listening -> learning -> forwarding before
traffic can flow again.

Usage:
    sudo containerlab deploy -t labs/stp-baseline/stp.clab.yml
    python experiments/stp_baseline.py --runs 3
Results: results/stp_baseline.csv
"""
import argparse
import csv
import re
import statistics
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INTERVAL = 0.01


def dexec(node, *cmd, check=True):
    return subprocess.run(["docker", "exec", f"clab-stp-{node}", *cmd],
                          capture_output=True, text=True, check=check)


def reachable():
    return dexec("h1", "ping", "-c", "1", "-W", "1", "10.99.0.2", check=False).returncode == 0


def wait_converged(timeout=120):
    start = time.time()
    while time.time() - start < timeout:
        if reachable():
            time.sleep(3)
            return time.time() - start
        time.sleep(1)
    raise SystemExit("STP network never converged - is the stp lab deployed?")


def port_states():
    out = []
    for sw in ("sw1", "sw2", "sw3"):
        for line in dexec(sw, "bridge", "link", "show").stdout.splitlines():
            m = re.search(r"\d+: (eth\d+).*state (\w+)", line)
            if m:
                out.append(f"{sw}:{m.group(1)}={m.group(2)}")
    return " ".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()
    print("Waiting for STP to converge (ports need ~30 s to reach forwarding)...")
    wait_converged()
    print("Port states:", port_states(), "\n")

    rows = []
    for run in range(1, args.runs + 1):
        ping = subprocess.Popen(["docker", "exec", "clab-stp-h1", "ping", "-q", "-c", "7000",
                                 "-i", str(INTERVAL), "-W", "1", "10.99.0.2"],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(3)
        dexec("sw1", "ip", "link", "set", "eth1", "down")       # cut sw1-sw2
        out, _ = ping.communicate()
        dexec("sw1", "ip", "link", "set", "eth1", "up")
        m = re.search(r"(\d+) packets transmitted, (\d+) received", out)
        sent, received = int(m.group(1)), int(m.group(2))
        outage = round((sent - received) * INTERVAL * 1000)
        rows.append({"failure": "link", "design": "stp", "run": run, "sent": sent,
                     "received": received, "outage_ms": outage})
        print(f"STP run {run}: lost {sent - received} pkts -> {outage} ms")
        time.sleep(5)
        wait_converged()

    out_file = ROOT / "results" / "stp_baseline.csv"
    out_file.parent.mkdir(exist_ok=True)
    with out_file.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    v = [r["outage_ms"] for r in rows]
    print(f"\nSTP link failure: mean {statistics.mean(v):,.0f} ms (min {min(v):,}, max {max(v):,})")
    print(f"Saved {out_file.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
