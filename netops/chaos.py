"""Chaos engine: injects random, labeled failures to build an AI training dataset.

Each episode = a healthy period (labeled "normal"), then one random failure for
20 s (labeled with its type and location), then recovery. The telemetry
collector runs alongside and records what the devices report; the labels are
kept in a separate file so the collector never sees the ground truth.

Failure types:
  link_down     a leaf-spine cable is cut
  link_flap     a cable goes down/up every second (unstable optic)
  packet_loss   a cable silently drops 10% of packets (gray failure, tc netem)
  silent_spine  a spine stops forwarding but its links stay up (hung switch)
  bgp_shutdown  a BGP session is administratively shut (operator mistake)

Usage (lab deployed):
    python -m netops.chaos --episodes 60
Output: results/telemetry.jsonl (raw telemetry), results/chaos_labels.csv (ground truth)
"""
import argparse
import csv
import random
import subprocess
import sys
import threading
import time

from netops.common import (BY_NAME, FABRIC_LINKS, HOSTS, INTENT, RESULTS, ROUTERS, SPINES,
                           container, dexec, vtysh, wait_healthy)

NORMAL_S, FAIL_S = 15, 20
TYPES = ["link_down", "link_flap", "packet_loss", "silent_spine", "bgp_shutdown"]


# ---------- background traffic ----------

def start_traffic():
    """UDP traffic inside each tenant, 8 parallel flows per tenant so ECMP spreads them."""
    for r in ROUTERS:  # hash on ports too (layer 4), like real data center switches
        dexec(r, "sysctl", "-w", "net.ipv4.fib_multipath_hash_policy=1", check=False)
    for t in INTENT["tenants"]:
        a, b = t["hosts"][0], t["hosts"][1]
        dexec(b["name"], "iperf3", "-s", "-D", check=False)
        subprocess.run(["docker", "exec", "-d", container(a["name"]), "iperf3", "-c",
                        b["ip"].split("/")[0], "-u", "-b", "3M", "-P", "8", "-l", "1000",
                        "-t", "86400"], check=False)
    time.sleep(3)


def stop_traffic():
    for h in HOSTS:
        dexec(h["name"], "sh", "-c", "pkill iperf3 || killall iperf3", check=False)


# ---------- failures ----------

def has_netem():
    leaf = FABRIC_LINKS[0]["leaf"]
    ok = dexec(leaf, "tc", "qdisc", "add", "dev", "lo", "root", "netem", "loss", "0%", check=False)
    dexec(leaf, "tc", "qdisc", "del", "dev", "lo", "root", check=False)
    return ok.returncode == 0


def inject(kind):
    """Start one failure. Returns (location, restore_function)."""
    if kind == "silent_spine":
        # every packet leaving the spine is dropped, links stay up (see experiments/failover.py)
        spine = random.choice(SPINES)
        ifaces = [l["ifname"] for l in BY_NAME[spine]["links"]]
        dexec(spine, "sh", "-c", "; ".join(f"tc qdisc add dev {i} root netem loss 100%" for i in ifaces))

        def restore():
            dexec(spine, "sh", "-c", "; ".join(f"tc qdisc del dev {i} root" for i in ifaces), check=False)
        return spine, restore

    link = random.choice(FABRIC_LINKS)
    leaf, ifname = link["leaf"], link["leaf_if"]

    if kind == "link_down":
        dexec(leaf, "ip", "link", "set", ifname, "down")
        return link["name"], lambda: dexec(leaf, "ip", "link", "set", ifname, "up")

    if kind == "link_flap":
        stop = threading.Event()

        def flap():
            while not stop.is_set():
                dexec(leaf, "ip", "link", "set", ifname, "down", check=False)
                stop.wait(1)
                dexec(leaf, "ip", "link", "set", ifname, "up", check=False)
                stop.wait(1)
        th = threading.Thread(target=flap, daemon=True)
        th.start()

        def restore():
            stop.set()
            th.join()
            dexec(leaf, "ip", "link", "set", ifname, "up", check=False)
        return link["name"], restore

    if kind == "packet_loss":
        dexec(leaf, "tc", "qdisc", "add", "dev", ifname, "root", "netem", "loss", "10%")
        return link["name"], lambda: dexec(leaf, "tc", "qdisc", "del", "dev", ifname, "root", check=False)

    if kind == "bgp_shutdown":
        asn = BY_NAME[leaf]["asn"]
        vtysh(leaf, "configure terminal", f"router bgp {asn}", f"neighbor {link['spine_ip']} shutdown")
        return link["name"], lambda: vtysh(leaf, "configure terminal", f"router bgp {asn}",
                                           f"no neighbor {link['spine_ip']} shutdown", check=False)
    raise ValueError(kind)


# ---------- main loop ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--episodes", type=int, default=60)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    random.seed(args.seed)

    types = list(TYPES)
    if not has_netem():
        raise SystemExit("tc netem is not available in the router image; it is needed for "
                         "packet_loss and silent_spine failures")

    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "telemetry.jsonl").unlink(missing_ok=True)
    collector = subprocess.Popen([sys.executable, "-m", "netops.collector"], stdout=subprocess.DEVNULL)
    labels_path = RESULTS / "chaos_labels.csv"
    rows = []
    pending_restore = None
    try:
        wait_healthy()
        start_traffic()
        print(f"Running {args.episodes} episodes (~{args.episodes * 50 // 60} min). Ctrl+C stops safely.\n")
        for ep in range(1, args.episodes + 1):
            wait_healthy()
            t0 = time.time()
            time.sleep(NORMAL_S)
            rows.append({"episode": ep, "kind": "normal", "location": "none",
                         "t_start": round(t0, 3), "t_end": round(time.time(), 3)})
            kind = random.choice(types)
            t1 = time.time()
            try:
                location, pending_restore = inject(kind)
            except subprocess.CalledProcessError as e:
                print(f"episode {ep}: could not inject {kind} ({e.stderr.strip()}), skipping")
                continue
            time.sleep(FAIL_S)
            t2 = time.time()
            pending_restore()
            pending_restore = None
            rows.append({"episode": ep, "kind": kind, "location": location,
                         "t_start": round(t1, 3), "t_end": round(t2, 3)})
            print(f"episode {ep:>3}/{args.episodes}: {kind:<13} at {location}", flush=True)
            with labels_path.open("w", newline="") as f:   # save as we go
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
    except KeyboardInterrupt:
        print("\nstopping early (data so far is saved)")
    finally:
        if pending_restore:
            pending_restore()
        stop_traffic()
        collector.terminate()
        collector.wait()
    print(f"\nSaved {len(rows)} labeled windows -> {labels_path.relative_to(RESULTS.parent)}")


if __name__ == "__main__":
    main()
