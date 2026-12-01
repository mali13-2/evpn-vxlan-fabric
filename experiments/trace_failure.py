#!/usr/bin/env python3
"""Trace ONE failure millisecond by millisecond, to explain an outage.

While a host pings at 100/s, this polls both leaves every ~100 ms and records
when each mechanism reacts: BFD session state, BGP session state, and the
number of ECMP paths in the kernel routing table. It then prints a timeline
relative to the moment of failure, next to when traffic stopped and resumed.

Usage (lab deployed):
    python experiments/trace_failure.py --failure silent --bfd on
    python experiments/trace_failure.py --failure silent --bfd off
"""
import argparse
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import failover as fx  # noqa: E402  (reuses the experiment's helpers)

DST_LEAF = fx.BY_NAME[fx.DST["leaf"]]
WATCH = [fx.SRC_LEAF, DST_LEAF]


def probe(leaf, spine, prefix):
    """BFD + BGP state towards `spine`, and number of paths to `prefix`, on `leaf`."""
    spine_ip = next(l["peer_ip"] for l in leaf["links"] if l["peer"] == spine)
    cmd = (f'vtysh -c "show bfd peers json"; echo @@@; '
           f'vtysh -c "show bgp ipv4 unicast summary json"; echo @@@; '
           f'ip -j route show {prefix}')
    out = fx.dexec(leaf["name"], "sh", "-c", cmd, check=False).stdout
    try:
        bfd, bgp, route = (json.loads(p) if p.strip() else [] for p in out.split("@@@"))
    except ValueError:
        return None
    bfd_state = next((p.get("status") for p in bfd if p.get("peer") == spine_ip), "none")
    bgp_state = bgp.get("peers", {}).get(spine_ip, {}).get("state", "none")
    paths = len(route[0].get("nexthops", [1])) if route else 0
    return {"bfd": bfd_state, "bgp": bgp_state, "paths": paths}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--failure", choices=["silent", "link"], default="silent")
    ap.add_argument("--bfd", choices=["on", "off"], default="on")
    args = ap.parse_args()
    bfd = args.bfd == "on"

    fx.set_bfd(bfd)
    fx.wait_healthy(bfd)
    ping = subprocess.Popen(["docker", "exec", fx.container(fx.SRC["name"]), "ping", "-D", "-O",
                             "-i", str(fx.INTERVAL), "-c", "1600", "-W", "1", fx.DST_IP],
                            stdout=subprocess.PIPE, text=True)
    time.sleep(1)
    uplink = fx.flow_path(fx.SRC_LEAF)   # path of THIS ping flow (ECMP hashes per flow)
    rev = fx.flow_path(DST_LEAF)
    spine = uplink["peer"]
    prefixes = {fx.SRC_LEAF["name"]: f"{DST_LEAF['loopback']}/32",
                DST_LEAF["name"]: f"{fx.SRC_LEAF['loopback']}/32"}
    print(f"Requests go via {spine}, replies via {rev['peer']}. Failing {spine} ({args.failure}), "
          f"BFD {args.bfd}. Watching {', '.join(l['name'] for l in WATCH)}...")

    events, stop = [], threading.Event()

    def watch(leaf):
        last = None
        while not stop.is_set():
            s = probe(leaf, spine, prefixes[leaf["name"]])
            if s and s != last:
                events.append((time.time(), leaf["name"], s))
                last = s
            time.sleep(0.05)

    threads = [threading.Thread(target=watch, args=(l,), daemon=True) for l in WATCH]
    for t in threads:
        t.start()
    time.sleep(0.5)
    t_fail = time.time()
    if args.failure == "silent":
        fx.silent_failure(spine)
    else:
        fx.dexec(fx.SRC_LEAF["name"], "ip", "link", "set", uplink["ifname"], "down")
    out, _ = ping.communicate()
    stop.set()
    for t in threads:
        t.join()
    if args.failure == "silent":
        fx.silent_restore(spine)
    else:
        fx.dexec(fx.SRC_LEAF["name"], "ip", "link", "set", uplink["ifname"], "up")

    replies = [float(m.group(1)) for m in re.finditer(r"\[(\d+\.\d+)\] \d+ bytes from", out)]
    after = [r for r in replies if r > t_fail]
    before = [r for r in replies if r <= t_fail]
    stopped = before[-1] if before else t_fail
    gaps = [(a, b) for a, b in zip([stopped] + after, after) if b - a > 0.05]
    resumed = gaps[0][1] if gaps else None

    def ms(t):
        return f"{(t - t_fail) * 1000:+8.0f} ms"

    print("\nTimeline (0 ms = failure injected):")
    timeline = [(t, f"{leaf:<6} BFD={s['bfd']:<5} BGP={s['bgp']:<12} ECMP paths={s['paths']}")
                for t, leaf, s in events]
    timeline += [(stopped, "TRAFFIC last reply before failure"), (t_fail, "FAILURE injected")]
    if resumed:
        timeline.append((resumed, "TRAFFIC resumed"))
    for t, what in sorted(timeline):
        print(f"  {ms(t)}  {what}")
    lost = 1600 - len(replies)
    print(f"\nLost {lost} of 1600 pings -> outage about {lost * fx.INTERVAL * 1000:.0f} ms")
    fx.set_bfd(fx.INTENT["fabric"]["bfd"]["enabled"])
    fx.wait_healthy(fx.INTENT["fabric"]["bfd"]["enabled"])


if __name__ == "__main__":
    main()
