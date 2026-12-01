"""Live AI failure detector: watches the fabric every second and explains problems.

Usage (lab deployed, model trained):
    python -m netops.detect
Then break something in a second terminal, for example:
    docker exec clab-dc1-leaf2 ip link set eth1 down
"""
import time
from concurrent.futures import ThreadPoolExecutor

import joblib
import pandas as pd

from netops.collector import snapshot
from netops.common import MODELS, ROUTERS
from netops.features import feature_row
from netops.train import predict_anomaly


def main():
    bundle = joblib.load(MODELS / "detector.joblib")
    cols = bundle["columns"]
    streak, last = 0, None
    print("Live AI detector running (Ctrl+C to stop)\n")
    with ThreadPoolExecutor(max_workers=len(ROUTERS)) as pool:
        prev = snapshot(pool)
        try:
            while True:
                time.sleep(1)
                cur = snapshot(pool)
                row = feature_row(prev, cur)
                prev = cur
                if row is None:
                    continue
                X = pd.DataFrame([row]).reindex(columns=cols, fill_value=0)
                f_stat, f_iso = predict_anomaly(bundle["anomaly"], X)
                anomalous = bool(f_stat[0] or f_iso[0])
                probs = bundle["kind"].predict_proba(X)[0]
                kind = bundle["kind"].classes_[probs.argmax()]
                clock = time.strftime("%H:%M:%S")
                if kind != "normal" or anomalous:
                    streak += 1
                else:
                    streak, last = 0, None
                if streak >= 2:
                    if kind == "normal":
                        print(f"{clock}  ANOMALY  unusual behaviour, type unclear")
                    else:
                        loc = bundle["location"].predict(X)[0]
                        msg = f"{clock}  ALERT  {kind} at {loc}  (confidence {probs.max():.0%})"
                        if msg[10:] != last:
                            print(msg, flush=True)
                            last = msg[10:]
                else:
                    print(f"{clock}  ok", flush=True)
        except KeyboardInterrupt:
            print("\nstopped")


if __name__ == "__main__":
    main()
