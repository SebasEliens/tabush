"""Run the land grab model end to end: cells, backtest, validation, current run, storage.

    uv run python -m tabush.risk.land_grab --municipio 1507300

Needs the ingests listed in :data:`tabush.risk.land_grab.cells.INPUT_LAYERS`
(see ``docs/land-grab-model.md``). Writes, under ``data/derived/land_grab/<run_id>/``:

- ``cells.parquet``: GeoParquet, one row per H3 cell with posterior and evidence
- ``run.json``: model version, priors, input snapshot dates and hashes, parameter
  summary and every validation result

and, when ``POSTGIS_URL`` is set, the same run into PostGIS for Martin to serve.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json

import numpy as np
import pandas as pd

from tabush.ingest import common
from tabush.risk.land_grab import cells as C
from tabush.risk.land_grab import model as M
from tabush.risk.land_grab import store
from tabush.risk.land_grab import validate as V

BACKTEST_TRAIN_YEAR = 2019  # features at end of 2019, clearing in PRODES 2020
BACKTEST_YEARS = [2021, 2022, 2023]


def load_cells(inputs: C.Inputs, codes: list[str]) -> pd.DataFrame:
    key = hashlib.sha256(
        json.dumps([inputs.snapshot_hashes(), sorted(codes), C.RESOLUTION]).encode()
    ).hexdigest()[:12]
    path = common.data_dir() / "derived" / "land_grab" / "cells" / f"{key}.parquet"
    if path.exists():
        return C.read(path)
    print("Building the H3 cell table (a few minutes)…")
    return C.read(C.save(C.build(inputs, codes), path))


def cell_output(scores: pd.DataFrame, f: pd.DataFrame, cells: pd.DataFrame) -> pd.DataFrame:
    """Scores plus the context and record ids the map's evidence panel shows."""
    c = cells.set_index("h3").loc[scores["h3"]]
    out = scores.copy()
    out["forest_frac"] = f["forest_frac"].to_numpy()
    out["recent_cleared_frac"] = f["recent_cleared_frac"].to_numpy()
    out["frontier_km"] = f["frontier_km"].to_numpy()
    out["old_frontier_km"] = f["old_frontier_km"].to_numpy()
    out["road_km"] = c["road_km"].to_numpy()
    out["indigenous_frac"] = f["x_indigenous"].to_numpy()
    out["public_pa_frac"] = f["x_public_pa"].to_numpy()
    out["town_km"] = c["town_km"].to_numpy()
    out["main_car_id"] = c["main_car_id"].to_numpy()
    out["main_car_size_class"] = c["main_car_size_class"].to_numpy()
    out["main_car_status"] = c["main_car_status"].to_numpy()
    out["embargo_count"] = c["embargo_ids"].apply(lambda v: len(C._as_list(v))).to_numpy()
    year_cols = [k for k in c.columns if k.startswith("cleared_") and k.endswith("_ha")]
    cleared = c[year_cols].to_numpy() > 1.0
    years = [int(k.split("_")[1]) for k in year_cols]
    out["evidence"] = [
        {
            "car_ids": C._as_list(car),
            "embargo_ids": C._as_list(emb),
            "territory_ids": C._as_list(ter),
            "prodes_years": [y for y, hit in zip(years, row, strict=True) if hit],
        }
        for car, emb, ter, row in zip(
            c["car_ids"], c["embargo_ids"], c["territory_ids"], cleared, strict=True
        )
    ]
    return out


def run(codes: list[str], n_fit: int, draws: int, chains: int) -> dict:
    inputs = C.load_inputs()
    cells = load_cells(inputs, codes)
    latest = max(int(k.split("_")[1]) for k in cells.columns if k.startswith("cleared_2"))
    print(f"{len(cells)} cells; PRODES up to {latest}")

    # 1. Temporal backtest: fit on 2019 -> 2020, forecast 2021–2023 with frozen parameters.
    train = C.features_at(cells, BACKTEST_TRAIN_YEAR)
    bt = M.fit(train, n_fit=n_fit, draws=draws, tune=draws, chains=chains)
    base = V.Baselines(train)
    years = {}
    for y in BACKTEST_YEARS:
        f = C.features_at(cells, y - 1)
        years[y] = (f, M.score(bt, f))
    backtest = V.backtest(years, base)

    # 2. Held-out known cases, scored from what was known at the end of 2020.
    f20 = C.features_at(cells, 2020)
    s20 = M.score(bt, f20)
    held = V.held_out(s20, C.years_held_out_labels(cells, after=2020), f20, base)

    # 3. Fairness on the 2021 forecast, where the outcome is known.
    f, s = years[BACKTEST_YEARS[0]]
    fair_bt = V.fairness(s, cells, f, f["cleared_next"].where(f["at_risk"]).to_numpy())

    # 4. Current run: fit on the latest published year, score now, forecast next year.
    ev = [*M.EVIDENCE_PRIORS, "car_status"]
    cur_train = C.features_at(cells, latest - 1, with_status=True)
    cur = M.fit(cur_train, evidence=ev, n_fit=n_fit, draws=draws, tune=draws, chains=chains)
    f_now = C.features_at(cells, latest, with_status=True)
    s_now = M.score(cur, f_now)
    fair_now = V.fairness(s_now, cells, f_now, None)

    out = cell_output(s_now, f_now, cells)
    hashes = inputs.snapshot_hashes()
    dates = inputs.snapshot_dates()
    run_hash = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()[:8]
    run_id = f"{cur.version}-{latest}-{run_hash}"
    result = {
        "run_id": run_id,
        "model_version": cur.version,
        "created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "municipalities": codes,
        "feature_year": latest,
        "forecast_year": latest + 1,
        "snapshot_date": max(dates.values()),
        "priors": M.priors(ev),
        "inputs": {k: {"snapshot_date": dates[k], "sha256": hashes[k]} for k in hashes},
        "parameters": {
            "current": _summary(cur),
            "backtest": _summary(bt),
            "drivers": M.DRIVERS,
            "clearing_drivers": M.CLEARING_DRIVERS,
            "evidence": ev,
            "labels": M.LABELS,
            "cells_fitted": cur.n_cells,
        },
        "validation": {
            "backtest_train_year": BACKTEST_TRAIN_YEAR,
            "backtest": backtest,
            "held_out": held,
            "fairness_backtest_2021": fair_bt,
            "fairness_current": fair_now,
        },
    }
    root = common.data_dir() / "derived" / "land_grab" / run_id
    store.to_geoparquet(out, root / "cells.parquet")
    (root / "run.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    _write_meta(result, out)
    print(f"run {run_id}\n  {root}")
    if store.write_run(result, out):
        print("  written to PostGIS (risk.model_runs, risk.land_grab_cells)")
    else:
        print("  POSTGIS_URL not set: skipped the database")
    return result


def _summary(fit: M.Fit) -> dict:
    s = fit.summary
    cols = [c for c in s.columns if c in ("mean", "sd", "r_hat", "ess_bulk")]
    cols += [c for c in s.columns if c.startswith("eti") or c.startswith("hdi")]
    return {
        "version": fit.version,
        "rows": {i: {c: _f(s.loc[i, c]) for c in cols} for i in s.index},
        "max_r_hat": _f(s["r_hat"].max()),
    }


def _f(v):
    try:
        return round(float(v), 4)
    except (TypeError, ValueError):
        return None


def _write_meta(result: dict, out: pd.DataFrame) -> None:
    """Small provenance file next to the public tiles, read by the map legend."""
    path = common.data_dir() / "tiles" / "land_grab.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    v = result["validation"]
    meta = {
        "layer": "land_grab",
        "run_id": result["run_id"],
        "model_version": result["model_version"],
        "feature_year": result["feature_year"],
        "forecast_year": result["forecast_year"],
        "created_at": result["created_at"],
        "inputs": result["inputs"],
        "labels": result["parameters"]["labels"],
        "evidence": result["parameters"]["evidence"],
        "drivers": result["parameters"]["drivers"],
        "cells": int(len(out)),
        "high_grab_cells": int((out["p_grab"] >= 0.5).sum()),
        "bbox": _bbox(out["h3"]),
        "backtest": {y: r["metrics"] for y, r in v["backtest"].items()},
        "held_out": v["held_out"],
        "fairness": v["fairness_backtest_2021"],
    }
    path.write_text(json.dumps(meta, indent=2, ensure_ascii=False))


def _bbox(ids: pd.Series) -> list[float]:
    import h3

    pts = np.array([h3.cell_to_latlng(c) for c in ids])
    return [
        round(float(pts[:, 1].min()), 4),
        round(float(pts[:, 0].min()), 4),
        round(float(pts[:, 1].max()), 4),
        round(float(pts[:, 0].max()), 4),
    ]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--municipio", action="append", help="IBGE code (default São Félix do Xingu)")
    p.add_argument("--fit-cells", type=int, default=20_000, help="cells subsampled for NUTS")
    p.add_argument("--draws", type=int, default=500)
    p.add_argument("--chains", type=int, default=4)
    a = p.parse_args()
    from dotenv import load_dotenv

    load_dotenv()
    run(a.municipio or ["1507300"], a.fit_cells, a.draws, a.chains)


if __name__ == "__main__":
    main()
