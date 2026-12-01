"""Telemetry collector: snapshots every router once per second.

For each router it records interface state and packet/drop counters, BGP
session state and BFD session state, and appends one JSON line per second to
results/telemetry.jsonl. The collector knows nothing about injected failures;
like a real monitoring system it only sees what the devices report.

Usage:
    python -m netops.collector                 # run until Ctrl+C
    python -m netops.collector --duration 60   # run for 60 s
"""
import argparse
import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

from netops.common import PEER_NAME, RESULTS, ROUTERS, container

PROBE = ('ip -j -s link show; echo "@@@"; '
         'vtysh -c "show bgp ipv4 unicast summary json"; echo "@@@"; '
         'vtysh -c "show bfd peers json"')


def sample(router):
    """One snapshot of one router, or None if it could not be read."""
    try:
        out = subprocess.run(["docker", "exec", container(router), "sh", "-c", PROBE],
                             capture_output=True, text=True, timeout=5).stdout
        links, bgp, bfd = (json.loads(p) for p in out.split("@@@"))
    except (subprocess.SubprocessError, ValueError):
        return None
    ifaces = {}
    for l in links:
        name = l.get("ifname", "")
        if not name.startswith("eth") or name == "eth0":   # eth0 = management, skip
            continue
        s = l.get("stats64", {})
        ifaces[name] = {
            "up": l.get("operstate") == "UP",
            "rx": s.get("rx", {}).get("packets", 0), "tx": s.get("tx", {}).get("packets", 0),
            "rx_drop": s.get("rx", {}).get("dropped", 0), "tx_drop": s.get("tx", {}).get("dropped", 0),
        }
    names = PEER_NAME[router]
    peers = {names.get(ip, ip): {"est": d.get("state") == "Established", "pfx": d.get("pfxRcd", 0)}
             for ip, d in bgp.get("peers", {}).items()}
    bfd_up = {names.get(p.get("peer"), p.get("peer")): p.get("status") == "up"
              for p in (bfd if isinstance(bfd, list) else [])}
    return {"if": ifaces, "bgp": peers, "bfd": bfd_up}


def snapshot(pool):
    t = time.time()
    nodes = dict(zip(ROUTERS, pool.map(sample, ROUTERS)))
    return {"t": round(t, 3), "nodes": nodes}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--duration", type=float, default=0, help="seconds to run (0 = until Ctrl+C)")
    ap.add_argument("--out", default=str(RESULTS / "telemetry.jsonl"))
    args = ap.parse_args()

    RESULTS.mkdir(exist_ok=True)
    start, n = time.time(), 0
    with open(args.out, "a") as f, ThreadPoolExecutor(max_workers=len(ROUTERS)) as pool:
        try:
            while not args.duration or time.time() - start < args.duration:
                tick = time.time()
                f.write(json.dumps(snapshot(pool)) + "\n")
                f.flush()
                n += 1
                if n % 30 == 0:
                    print(f"[collector] {n} samples", flush=True)
                time.sleep(max(0, 1 - (time.time() - tick)))
        except KeyboardInterrupt:
            pass
    print(f"[collector] stopped after {n} samples -> {args.out}")


if __name__ == "__main__":
    main()
