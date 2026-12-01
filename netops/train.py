"""Train and evaluate the AI failure detector.

Two models, both evaluated with episodes held out (GroupKFold), so the model is
always tested on failures it has never seen, not on neighbouring seconds of the
same failure (that would leak information and inflate the scores):

  1. Anomaly detector  - trained ONLY on normal traffic, so it answers "is
                         something wrong?" without ever having seen a failure.
                         Hybrid of two unsupervised methods:
                           - robust statistics: how many median-absolute-deviations
                             is any signal away from its normal value?
                           - Isolation Forest: is the combination of signals unusual?
                         (Isolation Forest alone is blind to signals that never
                         change in normal operation, e.g. "link up" = always 1,
                         because it can only split on ranges it saw in training.)
  2. Diagnosis model   - Random Forest. Answers "WHAT failed?" (failure type)
                         and "WHERE?" (which link or spine).

Baseline for comparison: the traditional rule "alarm if any BGP session is down".

Usage:
    python -m netops.train
Output: results/ml_report.txt, results/ml_metrics.json, results/*.png, models/detector.joblib
"""
import json

import joblib
import matplotlib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest, RandomForestClassifier
from sklearn.metrics import (ConfusionMatrixDisplay, classification_report, f1_score,
                             precision_score, recall_score)
from sklearn.model_selection import GroupKFold, cross_val_predict

from netops.common import MODELS, RESULTS
from netops import features

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

TEXT, MUTED, GRID = "#1f1f1f", "#6b6b6b", "#e6e6e6"


def fit_anomaly(Xn):
    """Fit both unsupervised detectors on normal rows only."""
    med = Xn.median()
    mad = (Xn - med).abs().median() * 1.4826
    scale = np.maximum(mad, np.maximum(Xn.std().fillna(0) * 0.1, 1e-3))
    z = ((Xn - med).abs() / scale).max(axis=1)
    threshold = float(np.quantile(z, 0.995) * 1.2)
    iso = IsolationForest(n_estimators=300, contamination=0.01, random_state=42).fit(Xn)
    return {"median": med, "scale": scale, "threshold": threshold, "iso": iso}


def predict_anomaly(model, X):
    """Returns (robust_stats_flag, isolation_forest_flag) arrays."""
    z = ((X - model["median"]).abs() / model["scale"]).max(axis=1).to_numpy()
    return z > model["threshold"], model["iso"].predict(X) == -1


def anomaly_scores(X, y_kind, groups, folds):
    """Both detectors, cross-validated by episode, trained on normal rows only."""
    f_stat = np.zeros(len(X), dtype=bool)
    f_iso = np.zeros(len(X), dtype=bool)
    for train_idx, test_idx in GroupKFold(n_splits=folds).split(X, y_kind, groups):
        normal = train_idx[(y_kind.iloc[train_idx] == "normal").to_numpy()]
        model = fit_anomaly(X.iloc[normal])
        f_stat[test_idx], f_iso[test_idx] = predict_anomaly(model, X.iloc[test_idx])
    return f_stat, f_iso


def detection_delays(df, flags, labels):
    """Seconds from failure start to the first of 2 consecutive anomaly flags."""
    out = []
    for w in labels:
        if w["kind"] == "normal":
            continue
        m = (df["episode"] == w["episode"]) & (df["kind"] == w["kind"])
        idx = df.index[m]
        f = flags[idx]
        hit = next((k for k in range(1, len(f)) if f[k] and f[k - 1]), None)
        out.append({"kind": w["kind"], "delay_s": None if hit is None
                    else round(df.loc[idx[hit], "t"] - w["t_start"], 1)})
    return out


def bar_chart(ax, names, values, title, xlabel, color="#257de0"):
    ax.barh(names, values, color=color, zorder=2)
    ax.invert_yaxis()
    ax.set_title(title, loc="left", fontsize=10, color=TEXT)
    ax.set_xlabel(xlabel, color=MUTED)
    ax.grid(axis="x", color=GRID, zorder=0)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)


def main():
    samples = features.load_samples(RESULTS / "telemetry.jsonl")
    labels = features.load_labels(RESULTS / "chaos_labels.csv")
    df = features.attach_labels(features.build(samples), labels)
    cols = features.feature_columns(df)
    X = df[cols].fillna(0)
    groups = df["episode"]
    n_ep = groups.nunique()
    folds = min(5, n_ep)
    y_any = df["kind"] != "normal"
    print(f"{len(df)} labeled seconds from {n_ep} episodes, {len(cols)} features\n")

    # ---- 1. anomaly detection vs. the BGP-down baseline ----
    f_stat, f_iso = anomaly_scores(X, df["kind"], groups, folds)
    flags = f_stat | f_iso
    bgp_cols = [c for c in cols if c.endswith(".est")]
    baseline = (X[bgp_cols] == 0).any(axis=1).to_numpy()
    per_kind = {}
    for k in sorted(df["kind"].unique()):
        if k == "normal":
            continue
        m = (df["kind"] == k).to_numpy()
        per_kind[k] = {"ai_recall": round(flags[m].mean(), 3), "bgp_rule_recall": round(baseline[m].mean(), 3)}
    def scores(pred):
        return {"precision": round(precision_score(y_any, pred, zero_division=0), 3),
                "recall": round(recall_score(y_any, pred), 3),
                "f1": round(f1_score(y_any, pred), 3)}
    anomaly = {
        "ai_hybrid": scores(flags),
        "ai_robust_stats_only": scores(f_stat),
        "ai_isolation_forest_only": scores(f_iso),
        "bgp_rule_baseline": scores(baseline),
        "recall_by_failure": per_kind,
    }
    delays = pd.DataFrame(detection_delays(df, flags, labels))
    anomaly["median_detection_delay_s"] = (delays.dropna().groupby("kind")["delay_s"].median().to_dict()
                                           if not delays.empty else {})

    # ---- 2. diagnosis: what failed and where ----
    rf = RandomForestClassifier(n_estimators=400, class_weight="balanced", random_state=42, n_jobs=-1)
    gkf = GroupKFold(n_splits=folds)
    pred_kind = cross_val_predict(rf, X, df["kind"], groups=groups, cv=gkf)
    fail = (df["kind"] != "normal").to_numpy()
    pred_loc = cross_val_predict(rf, X[fail], df["location"][fail], groups=groups[fail],
                                 cv=GroupKFold(n_splits=min(folds, groups[fail].nunique())))
    diagnosis = {
        "type_accuracy": round(float((pred_kind == df["kind"]).mean()), 3),
        "type_macro_f1": round(f1_score(df["kind"], pred_kind, average="macro"), 3),
        "location_accuracy": round(float((pred_loc == df["location"][fail]).mean()), 3),
    }

    # ---- final models on all data, saved for the live detector ----
    MODELS.mkdir(exist_ok=True)
    anomaly_model = fit_anomaly(X[~y_any.to_numpy()])
    kind_model = RandomForestClassifier(n_estimators=400, class_weight="balanced",
                                        random_state=42, n_jobs=-1).fit(X, df["kind"])
    loc_model = RandomForestClassifier(n_estimators=400, class_weight="balanced",
                                       random_state=42, n_jobs=-1).fit(X[fail], df["location"][fail])
    joblib.dump({"columns": cols, "anomaly": anomaly_model, "kind": kind_model, "location": loc_model},
                MODELS / "detector.joblib")

    # ---- reports and charts ----
    metrics = {"dataset": {"seconds": len(df), "episodes": int(n_ep), "features": len(cols)},
               "anomaly_detection": anomaly, "diagnosis": diagnosis}
    (RESULTS / "ml_metrics.json").write_text(json.dumps(metrics, indent=2))
    report = (f"=== Failure TYPE (cross-validated by episode) ===\n"
              f"{classification_report(df['kind'], pred_kind, zero_division=0)}\n"
              f"=== Failure LOCATION (failure rows only) ===\n"
              f"{classification_report(df['location'][fail], pred_loc, zero_division=0)}")
    (RESULTS / "ml_report.txt").write_text(report)

    fig, ax = plt.subplots(figsize=(7, 6), dpi=200)
    ConfusionMatrixDisplay.from_predictions(df["kind"], pred_kind, ax=ax, cmap="Blues",
                                            colorbar=False, xticks_rotation=35)
    ax.set_title("Failure type: true vs. predicted (held-out episodes)", loc="left", fontsize=10)
    fig.tight_layout()
    fig.savefig(RESULTS / "confusion_type.png")

    imp = pd.Series(kind_model.feature_importances_, index=cols).nlargest(15)
    fig, ax = plt.subplots(figsize=(8, 5.5), dpi=200)
    bar_chart(ax, imp.index, imp.values, "Top 15 signals the AI uses to diagnose failures", "importance")
    fig.tight_layout()
    fig.savefig(RESULTS / "feature_importance.png")

    kinds = list(per_kind)
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=200)
    y = np.arange(len(kinds))
    ax.barh(y - 0.2, [per_kind[k]["bgp_rule_recall"] * 100 for k in kinds], 0.38,
            color="#257de0", label="Traditional rule: BGP session down", zorder=2)
    ax.barh(y + 0.2, [per_kind[k]["ai_recall"] * 100 for k in kinds], 0.38,
            color="#f47230", label="AI anomaly detector", zorder=2)
    ax.set_yticks(y, kinds)
    ax.invert_yaxis()
    ax.set_xlim(0, 100)
    ax.set_xlabel("% of failure seconds detected (recall)", color=MUTED)
    ax.set_title("Which failures get noticed?", loc="left", fontsize=10, color=TEXT)
    ax.grid(axis="x", color=GRID, zorder=0)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.legend(frameon=False, fontsize=8, loc="lower right")
    fig.tight_layout()
    fig.savefig(RESULTS / "detection_vs_baseline.png")

    print(json.dumps(metrics, indent=2))
    print(f"\n{report}")
    print("Saved results/ml_metrics.json, ml_report.txt, confusion_type.png, "
          "feature_importance.png, detection_vs_baseline.png and models/detector.joblib")


if __name__ == "__main__":
    main()
