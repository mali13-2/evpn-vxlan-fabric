"""Feature engineering: raw telemetry -> one feature row per second.

Raw counters are turned into rates, and a few network-aware features are added:
  link.<leaf>-<spine>.loss_up / loss_down  packets sent on one end but not
                                            received on the other (conservation
                                            of packets) -> reveals gray failures
  <spine>.fwd_ratio                         packets out / packets in on a spine
                                            -> reveals a spine that stops forwarding
"""
import csv
import json

import pandas as pd

from netops.common import FABRIC_LINKS, NODES, SPINES


def load_samples(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def feature_row(prev, cur):
    """Features for one second, from two consecutive snapshots (None if data is missing)."""
    dt = cur["t"] - prev["t"]
    if dt <= 0:
        return None
    row, rates = {"t": cur["t"]}, {}
    for n in NODES:
        r = n["name"]
        a, b = prev["nodes"].get(r), cur["nodes"].get(r)
        if not a or not b:
            return None
        for link in n["links"]:
            i = link["ifname"]
            ia, ib = a["if"].get(i), b["if"].get(i)
            if not ia or not ib:
                return None
            tx = max(0, ib["tx"] - ia["tx"]) / dt
            rx = max(0, ib["rx"] - ia["rx"]) / dt
            drops = max(0, ib["rx_drop"] + ib["tx_drop"] - ia["rx_drop"] - ia["tx_drop"]) / dt
            rates[(r, i)] = (tx, rx)
            row[f"{r}.{i}.up"] = int(ib["up"])
            row[f"{r}.{i}.tx_pps"] = tx
            row[f"{r}.{i}.rx_pps"] = rx
            row[f"{r}.{i}.drop_ps"] = drops
            peer = link["peer"]
            row[f"{r}.bgp.{peer}.est"] = int(b["bgp"].get(peer, {}).get("est", False))
            row[f"{r}.bgp.{peer}.pfx"] = b["bgp"].get(peer, {}).get("pfx", 0)
            row[f"{r}.bfd.{peer}.up"] = int(b["bfd"].get(peer, False))
    for L in FABRIC_LINKS:
        ltx, lrx = rates[(L["leaf"], L["leaf_if"])]
        stx, srx = rates[(L["spine"], L["spine_if"])]
        row[f"link.{L['name']}.loss_up"] = max(0.0, ltx - srx) / max(ltx, 1.0)
        row[f"link.{L['name']}.loss_down"] = max(0.0, stx - lrx) / max(stx, 1.0)
    for s in SPINES:
        ifs = [l["ifname"] for l in next(n for n in NODES if n["name"] == s)["links"]]
        tx = sum(rates[(s, i)][0] for i in ifs)
        rx = sum(rates[(s, i)][1] for i in ifs)
        row[f"{s}.fwd_ratio"] = tx / max(rx, 1.0)
    return row


def build(samples):
    rows = [feature_row(p, c) for p, c in zip(samples, samples[1:])]
    return pd.DataFrame([r for r in rows if r])


def load_labels(path):
    with open(path) as f:
        return [dict(r, t_start=float(r["t_start"]), t_end=float(r["t_end"]),
                     episode=int(r["episode"])) for r in csv.DictReader(f)]


def attach_labels(df, labels):
    """Give each row the label of the window it falls in; drop transition rows."""
    kind, loc, ep = [], [], []
    for t in df["t"]:
        w = next((x for x in labels if x["t_start"] <= t <= x["t_end"]), None)
        kind.append(w["kind"] if w else None)
        loc.append(w["location"] if w else None)
        ep.append(w["episode"] if w else None)
    df = df.assign(kind=kind, location=loc, episode=ep)
    return df.dropna(subset=["kind"]).reset_index(drop=True)


def feature_columns(df):
    return [c for c in df.columns if c not in ("t", "kind", "location", "episode")]
