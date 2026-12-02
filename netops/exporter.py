"""Prometheus exporter: serves the fabric's live telemetry (and the AI verdict) on :9200/metrics.

Every second it snapshots all routers with the same collector the AI uses,
turns the snapshot into Prometheus metrics, and, if the trained model exists,
runs the live AI detector and publishes its verdict as metrics too.

Usage (lab deployed):
    python -m netops.exporter
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pandas as pd

from netops.collector import snapshot
from netops.common import MODELS, ROUTERS
from netops.features import feature_row

PORT = 9200
STATE = {"text": "# no data yet\n"}


def load_model():
    try:
        import joblib
        from netops.train import predict_anomaly
        return joblib.load(MODELS / "detector.joblib"), predict_anomaly
    except Exception as e:  # model not trained yet: export telemetry only
        print(f"[exporter] AI model not loaded ({e}); exporting telemetry only")
        return None, None


def render(cur, ai):
    lines = []

    def m(name, value, **labels):
        lab = ",".join(f'{k}="{v}"' for k, v in labels.items())
        lines.append(f"{name}{{{lab}}} {value}" if lab else f"{name} {value}")

    for router, node in cur["nodes"].items():
        if not node:
            m("fabric_router_reachable", 0, router=router)
            continue
        m("fabric_router_reachable", 1, router=router)
        for ifname, i in node["if"].items():
            m("fabric_interface_up", int(i["up"]), router=router, ifname=ifname)
            m("fabric_interface_tx_packets_total", i["tx"], router=router, ifname=ifname)
            m("fabric_interface_rx_packets_total", i["rx"], router=router, ifname=ifname)
        for peer, p in node["bgp"].items():
            m("fabric_bgp_session_up", int(p["est"]), router=router, peer=peer)
            m("fabric_bgp_prefixes_received", p["pfx"], router=router, peer=peer)
        for peer, up in node["bfd"].items():
            m("fabric_bfd_session_up", int(up), router=router, peer=peer)
    if ai is not None:
        m("fabric_ai_alert", int(ai["alert"]))
        if ai["alert"]:
            m("fabric_ai_diagnosis", 1, kind=ai["kind"], location=ai["location"])
        m("fabric_ai_confidence", round(ai["confidence"], 3))
    return "\n".join(lines) + "\n"


def loop():
    bundle, predict_anomaly = load_model()
    streak = 0
    with ThreadPoolExecutor(max_workers=len(ROUTERS)) as pool:
        prev = snapshot(pool)
        while True:
            tick = time.time()
            cur = snapshot(pool)
            ai = None
            if bundle is not None:
                row = feature_row(prev, cur)
                if row is not None:
                    X = pd.DataFrame([row]).reindex(columns=bundle["columns"], fill_value=0)
                    f_stat, f_iso = predict_anomaly(bundle["anomaly"], X)
                    probs = bundle["kind"].predict_proba(X)[0]
                    kind = bundle["kind"].classes_[probs.argmax()]
                    bad = kind != "normal" or bool(f_stat[0] or f_iso[0])
                    streak = streak + 1 if bad else 0
                    alert = streak >= 2
                    loc = bundle["location"].predict(X)[0] if alert and kind != "normal" else "unknown"
                    ai = {"alert": alert, "kind": kind if kind != "normal" else "anomaly",
                          "location": loc, "confidence": float(probs.max())}
            prev = cur
            STATE["text"] = render(cur, ai)
            time.sleep(max(0, 1 - (time.time() - tick)))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = STATE["text"].encode()
        self.send_response(200 if self.path.startswith("/metrics") else 404)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    threading.Thread(target=loop, daemon=True).start()
    print(f"[exporter] serving http://localhost:{PORT}/metrics  (Ctrl+C to stop)")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
