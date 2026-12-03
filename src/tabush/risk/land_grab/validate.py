"""Checks for the land grab model: backtest, held-out cases, baselines, calibration, fairness.

- **Temporal backtest.** Fit on one year (features at the end of 2019, clearing in the
  2020 PRODES year), freeze the parameters, then forecast each of 2021, 2022 and 2023
  from the data available at the end of the year before. Compare with PRODES.
- **Baselines.** Distance to recent clearing alone (logistic), last three years' clearing
  (persistence), and a flat logistic regression on the same drivers and signals (a
  standard classifier with no latent state and no detection model).
- **Held-out known cases.** Cells that got their *first* IBAMA embargo after the
  backtest year, and cells in CAR claims the state has since cancelled. Neither was
  shown to the backtest model. How well does the grab posterior rank them?
- **Calibration.** Forecast probability vs observed share, in deciles.
- **Fairness.** Scores, flag rates and false-alarm rates by the size class of the CAR
  claim covering the cell (family farms are "small", up to 4 fiscal modules), by
  remoteness and by data coverage (embargo detection probability).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from tabush.risk.land_grab.model import CLEARING_DRIVERS, DRIVERS


def metrics(y: np.ndarray, p: np.ndarray) -> dict:
    y = np.asarray(y, bool)
    order = np.argsort(-p)
    top = order[: max(1, len(p) // 10)]
    return {
        "n": int(len(y)),
        "positives": int(y.sum()),
        "auc": round(float(roc_auc_score(y, p)), 3),
        "avg_precision": round(float(average_precision_score(y, p)), 3),
        "brier": round(float(brier_score_loss(y, np.clip(p, 0, 1))), 4),
        # Share of all cleared cells that fall in the 10% of cells ranked riskiest.
        "top_decile_capture": round(float(y[top].sum() / max(1, y.sum())), 3),
    }


def calibration(y: np.ndarray, p: np.ndarray, bins: int = 10) -> list[dict]:
    df = pd.DataFrame({"y": y.astype(float), "p": p})
    df["bin"] = pd.qcut(df["p"].rank(method="first"), bins, labels=False)
    g = df.groupby("bin").agg(predicted=("p", "mean"), observed=("y", "mean"), n=("y", "size"))
    return [{k: round(float(v), 4) for k, v in row.items()} for _, row in g.iterrows()]


class Baselines:
    """Simple models fitted on the same training year as the Bayesian model."""

    def __init__(self, train: pd.DataFrame):
        t = train[train["at_risk"] & train["cleared_next"].notna()]
        y = t["cleared_next"].to_numpy() > 0
        self.frontier = LogisticRegression().fit(t[["x_frontier"]], y)
        self.flat_cols = sorted(set(DRIVERS + CLEARING_DRIVERS)) + [
            c for c in t.columns if c.startswith("y_")
        ]
        self.flat = LogisticRegression(max_iter=2000).fit(t[self.flat_cols].astype(float), y)

    def scores(self, f: pd.DataFrame) -> dict[str, np.ndarray]:
        return {
            "distance_to_frontier": self.frontier.predict_proba(f[["x_frontier"]])[:, 1],
            "persistence": f["recent_cleared_frac"].to_numpy(),
            "flat_logistic": self.flat.predict_proba(f[self.flat_cols].astype(float))[:, 1],
        }


def backtest(years: dict[int, tuple[pd.DataFrame, pd.DataFrame]], baselines: Baselines) -> dict:
    """``years`` maps a forecast year to (features of the year before, model scores)."""
    out = {}
    for year, (f, sc) in years.items():
        risk = (f["at_risk"] & f["cleared_next"].notna()).to_numpy()
        y = f["cleared_next"].to_numpy()[risk] > 0
        models = {"bayesian": sc["p_clear"].to_numpy()}
        models |= {k: v for k, v in baselines.scores(f).items()}
        out[str(year)] = {
            "metrics": {k: metrics(y, v[risk]) for k, v in models.items()},
            "calibration": calibration(y, models["bayesian"][risk]),
        }
    return out


def held_out(scores: pd.DataFrame, labels: pd.DataFrame, f: pd.DataFrame, b: Baselines) -> dict:
    """AUC of the grab posterior (and baselines) for known cases the fit never saw."""
    df = scores.merge(labels, on="h3")
    base = b.scores(f)
    cands = {
        "bayesian_grab": df["p_grab"].to_numpy(),
        "bayesian_prior_only": df["p_prior"].to_numpy(),
        **{k: v for k, v in base.items()},
    }
    out = {}
    # New embargoes: among cells with no embargo up to the backtest year.
    m = ~df["embargo_before"].to_numpy()
    y = df["new_embargo"].to_numpy()[m]
    out["first_embargo_after"] = {
        "positives": int(y.sum()),
        "n": int(m.sum()),
        "auc": {k: round(float(roc_auc_score(y, v[m])), 3) for k, v in cands.items()},
    }
    # Cancelled vs active CAR claims (cells covered by exactly one of the two).
    m = (df["car_cancelled"] ^ df["car_active"]).to_numpy()
    y = df["car_cancelled"].to_numpy()[m]
    out["car_cancelled_vs_active"] = {
        "positives": int(y.sum()),
        "n": int(m.sum()),
        "auc": {k: round(float(roc_auc_score(y, v[m])), 3) for k, v in cands.items()},
    }
    return out


def fairness(
    scores: pd.DataFrame, cells: pd.DataFrame, f: pd.DataFrame, outcome: np.ndarray | None
) -> dict:
    """Score and flag rates by group. A cell is "flagged" if it is in the top 10% of grab
    scores; a false alarm is a flagged cell that was not cleared in the next year."""
    df = scores.merge(cells[["h3", "main_car_size_class", "town_km"]], on="h3")
    df["size_class"] = df["main_car_size_class"].fillna("no CAR claim")
    df["remoteness"] = pd.qcut(df["town_km"], 3, labels=["near town", "middle", "remote"])
    if "detect_embargo" in df:
        df["coverage"] = pd.qcut(
            df["detect_embargo"].rank(method="first"), 3, labels=["low", "medium", "high"]
        )
    flag_at = np.quantile(df["p_grab"], 0.9)
    df["flagged"] = df["p_grab"] >= flag_at
    df["interval_width"] = df["p_grab_hi"] - df["p_grab_lo"]
    if outcome is not None:
        df["cleared"] = outcome
    out = {"flag_threshold": round(float(flag_at), 3)}
    for group in ["size_class", "remoteness", "coverage"]:
        if group not in df:
            continue
        rows = {}
        for name, g in df.groupby(group, observed=True):
            row = {
                "cells": int(len(g)),
                "mean_p_grab": round(float(g["p_grab"].mean()), 3),
                "flag_rate": round(float(g["flagged"].mean()), 3),
                "mean_interval_width": round(float(g["interval_width"].mean()), 3),
            }
            if outcome is not None:
                ok = g["cleared"].notna()
                neg = ok & (g["cleared"] == 0)
                row["false_alarm_rate"] = round(float(g.loc[neg, "flagged"].mean()), 3)
                row["observed_clearing"] = round(float(g.loc[ok, "cleared"].mean()), 4)
                row["mean_p_clear"] = round(float(g.loc[ok, "p_clear"].mean()), 4)
            rows[str(name)] = row
        out[group] = rows
    return out
