"""H3 cell table for the land grab model: one row per res-8 cell, all layers joined.

Every input layer is reduced to numbers per H3 cell (resolution 8, ~74 ha), the spatial
join key of the platform. Static columns (area, distances, territory shares, cleared
hectares per PRODES year) are computed once; :func:`features_at` then derives what was
*knowable at the end of a given year*, so a backtest never sees the future.

Geometry stays in the source layers (PostGIS in production); the cell table only holds
numbers, the H3 index and the ids of the records behind each signal.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import h3
import numpy as np
import pandas as pd
import shapely
from scipy.spatial import cKDTree

from tabush.geo import AREA_CRS, STORAGE_CRS, assert_crs, assert_valid
from tabush.ingest import common

RESOLUTION = 8
BLOCK_RESOLUTION = 5  # ~250 km² parents: the hierarchy's lower level and the CV blocks
FIRST_PRODES_YEAR = 2008

INPUT_LAYERS = [
    "municipalities",
    "deforestation",
    "embargoes",
    "rural_properties",
    "indigenous_lands",
    "protected_areas",
    "roads",
    "places",
]


@dataclass
class Inputs:
    layers: dict[str, gpd.GeoDataFrame]
    paths: dict[str, Path]

    def snapshot_dates(self) -> dict[str, str]:
        return {k: str(v["snapshot_date"].iloc[0]) for k, v in self.layers.items()}

    def snapshot_hashes(self) -> dict[str, str]:
        """SHA-256 of each input file, so a run can be tied to the exact data it saw."""
        return {k: sha256(p) for k, p in self.paths.items()}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_inputs() -> Inputs:
    paths = {}
    for layer in INPUT_LAYERS:
        p = common.latest_snapshot(layer)
        if p is None:
            raise FileNotFoundError(f"No snapshot of {layer}; run its tabush.ingest module first")
        paths[layer] = p
    layers = {k: gpd.read_parquet(p) for k, p in paths.items()}
    for gdf in layers.values():
        assert_crs(gdf)
    return Inputs(layers, paths)


def grid(municipalities: gpd.GeoDataFrame, codes: list[str] | None = None) -> gpd.GeoDataFrame:
    """H3 cells whose centres fall inside the municipalities, as hexagon polygons."""
    mun = municipalities if codes is None else municipalities[municipalities.source_id.isin(codes)]
    cells: dict[str, str] = {}
    for code, geom in zip(mun["source_id"], mun.to_crs(4326).geometry, strict=True):
        for c in h3.geo_to_cells(geom, RESOLUTION):
            cells[c] = str(code)
    ids = sorted(cells)
    polys = [shapely.Polygon([(lng, lat) for lat, lng in h3.cell_to_boundary(c)]) for c in ids]
    gdf = gpd.GeoDataFrame(
        {
            "h3": ids,
            "municipality_code": [cells[c] for c in ids],
            "block": [h3.cell_to_parent(c, BLOCK_RESOLUTION) for c in ids],
        },
        geometry=polys,
        crs=4326,
    ).to_crs(STORAGE_CRS)
    assert_valid(gdf)
    return gdf


def _area_by_cell(cells_eq: gpd.GeoDataFrame, polys: gpd.GeoDataFrame, by: str | None = None):
    """Hectares of ``polys`` inside each cell (optionally split by a column), in AREA_CRS."""
    polys = polys[[*([by] if by else []), "geometry"]].explode(index_parts=False)
    polys = polys.to_crs(AREA_CRS).reset_index(drop=True)
    # Reprojection can make a valid polygon invalid (self-touching rings); fix again.
    polys["geometry"] = shapely.make_valid(polys.geometry.values)
    pairs = gpd.sjoin(cells_eq[["h3", "geometry"]], polys, predicate="intersects", how="inner")
    if pairs.empty:
        return pd.DataFrame(index=cells_eq["h3"])
    other = polys.geometry.values[pairs["index_right"].to_numpy()]
    ha = shapely.area(shapely.intersection(pairs.geometry.values, other)) / 10_000
    df = pd.DataFrame({"h3": pairs["h3"].to_numpy(), "ha": ha})
    if by:
        df[by] = pairs[by].to_numpy()
        return df.pivot_table(index="h3", columns=by, values="ha", aggfunc="sum")
    return df.groupby("h3")["ha"].sum().to_frame()


def _nearest_km(points_eq: np.ndarray, targets: gpd.GeoSeries) -> np.ndarray:
    """Distance from each point to the nearest target geometry, km (AREA_CRS)."""
    if targets.empty:
        return np.full(len(points_eq), np.nan)
    pts = gpd.GeoSeries(shapely.points(points_eq), crs=AREA_CRS)
    tgt = gpd.GeoDataFrame(geometry=targets.to_crs(AREA_CRS).reset_index(drop=True))
    j = gpd.sjoin_nearest(gpd.GeoDataFrame(geometry=pts), tgt, distance_col="d")
    return j.groupby(level=0)["d"].min().reindex(range(len(pts))).to_numpy() / 1000


def build(inputs: Inputs, codes: list[str] | None = None) -> pd.DataFrame:
    """The static cell table. Columns are documented in :data:`STATIC_COLUMNS`."""
    L = inputs.layers
    cells = grid(L["municipalities"], codes)
    eq = cells.to_crs(AREA_CRS)
    centres = np.column_stack([eq.geometry.centroid.x, eq.geometry.centroid.y])
    out = pd.DataFrame({"h3": cells["h3"], "block": cells["block"]})
    out["municipality_code"] = cells["municipality_code"].to_numpy()
    out["area_ha"] = eq.area.to_numpy() / 10_000
    idx = out.set_index("h3").index

    # PRODES: never-forest and water, cleared before 2008, cleared per year.
    d = L["deforestation"]
    static = _area_by_cell(eq, d[d.kind != "yearly"], by="kind").reindex(idx).fillna(0)
    for kind in ("no_forest", "water", "before_2008"):
        out[f"{kind}_ha"] = static.get(kind, pd.Series(0.0, index=idx)).to_numpy()
    yearly = d[d.kind == "yearly"].assign(year=lambda x: x["year"].astype(int))
    by_year = _area_by_cell(eq, yearly, by="year").reindex(idx).fillna(0)
    for y in range(FIRST_PRODES_YEAR, int(yearly["year"].max()) + 1):
        out[f"cleared_{y}_ha"] = by_year.get(y, pd.Series(0.0, index=idx)).to_numpy()

    # Territories: indigenous lands and protected areas that must be public land.
    ti = L["indigenous_lands"]
    pa = L["protected_areas"]
    out["indigenous_ha"] = _area_by_cell(eq, ti).reindex(idx)["ha"].fillna(0).to_numpy()
    pub = pa[pa["public_domain"]]
    out["public_pa_ha"] = _area_by_cell(eq, pub).reindex(idx)["ha"].fillna(0).to_numpy()
    centre_pts = gpd.GeoDataFrame(
        {"h3": cells["h3"].to_numpy()}, geometry=eq.geometry.centroid.to_crs(STORAGE_CRS)
    )
    out["territory_ids"] = _ids_at_centre(
        centre_pts, pd.concat([ti, pub])[["source_id", "geometry"]]
    )

    # Access and enforcement.
    out["road_km"] = _nearest_km(centres, L["roads"].geometry)
    places = L["places"]
    towns = places[places["kind"].isin(["city", "village"])]
    out["town_km"] = _nearest_km(centres, towns.geometry)

    # CAR claims covering the cell centre (private properties only).
    car = L["rural_properties"]
    iru = car[car["property_type"] == "IRU"]
    hits = gpd.sjoin(
        centre_pts,
        iru[["source_id", "status", "size_class", "registered_on", "area_ha", "geometry"]],
        predicate="within",
    )
    hits["registered_year"] = pd.to_datetime(hits["registered_on"]).dt.year
    out = out.merge(_car_summary(hits), how="left", left_on="h3", right_index=True)

    # Embargoes intersecting the cell, with their years.
    emb = L["embargoes"]
    emb = emb[~emb["cancelled"] & emb["source_id"].notna()]
    ej = gpd.sjoin(
        cells[["h3", "geometry"]],
        emb[["source_id", "year", "geometry"]],
        predicate="intersects",
    )
    ej = ej.dropna(subset=["year"])
    out = out.merge(
        ej.groupby("h3").agg(
            embargo_years=("year", lambda s: sorted(set(int(v) for v in s))),
            embargo_ids=("source_id", lambda s: sorted(set(s))),
        ),
        how="left",
        left_on="h3",
        right_index=True,
    )
    out["embargo_years"] = out["embargo_years"].apply(_as_list)
    out["embargo_ids"] = out["embargo_ids"].apply(_as_list)
    out["source"] = "tabush land grab cells"
    out["snapshot_date"] = max(inputs.snapshot_dates().values())
    return out.reset_index(drop=True)


def _as_list(v) -> list:
    """List cells come back from Parquet as arrays, and as NaN where a merge found nothing."""
    if isinstance(v, list):
        return v
    if isinstance(v, np.ndarray):
        return v.tolist()
    return []


def save(cells: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cells.to_parquet(path)
    return path


def read(path: Path) -> pd.DataFrame:
    import pyarrow.parquet as pq

    return pq.read_table(path).to_pandas(ignore_metadata=True)


def _ids_at_centre(pts: gpd.GeoDataFrame, polys: gpd.GeoDataFrame) -> list[list[str]]:
    j = gpd.sjoin(pts, polys.to_crs(pts.crs), predicate="within")
    ids = j.groupby("h3")["source_id"].agg(lambda s: sorted(set(map(str, s))))
    return [ids.get(h, []) for h in pts["h3"]]


def _car_summary(hits: pd.DataFrame) -> pd.DataFrame:
    """Per cell: claims covering it, the largest claim's attributes, statuses."""
    hits = hits.sort_values("area_ha", ascending=False)
    g = hits.groupby("h3")
    main = g.first()
    return pd.DataFrame(
        {
            "car_ids": g["source_id"].agg(list),
            "car_registered_years": g["registered_year"].agg(list),
            "car_statuses": g["status"].agg(list),
            "main_car_id": main["source_id"],
            "main_car_size_class": main["size_class"],
            "main_car_status": main["status"],
        }
    )


def features_at(cells: pd.DataFrame, year: int, with_status: bool = False) -> pd.DataFrame:
    """What was knowable at the end of PRODES year ``year``, plus next year's outcome.

    Columns: drivers (``x_*``), evidence (``y_*``) with observation masks (``m_*``),
    detection covariates (``w_*``), the outcome ``cleared_next`` (NaN if not yet
    published) and ``at_risk`` (enough forest left to be cleared).

    ``with_status`` adds the CAR's current review status as evidence. SICAR publishes
    no history of statuses, so it is only valid for the latest year, never a backtest.
    """
    c = cells
    area = c["area_ha"].to_numpy()
    cleared = {
        y: c[f"cleared_{y}_ha"].to_numpy()
        for y in range(FIRST_PRODES_YEAR, 3000)
        if f"cleared_{y}_ha" in c
    }

    def forest_frac(end: int) -> np.ndarray:
        gone = c["no_forest_ha"] + c["water_ha"] + c["before_2008_ha"]
        gone = gone.to_numpy() + sum(v for y, v in cleared.items() if y <= end)
        return np.clip(1 - gone / area, 0, 1)

    f = pd.DataFrame({"h3": c["h3"], "block": c["block"]})
    f["forest_frac"] = forest_frac(year)
    recent = sum(cleared.get(y, 0) for y in (year - 2, year - 1, year))
    f["recent_cleared_frac"] = np.clip(recent / area, 0, 1)

    # Distance from each cell to the clearing frontier (km): the last three years, and
    # the three years before that. The older one drives the grab prior, so the prior
    # doesn't just restate the "recent clearing" evidence.
    pts = np.column_stack(h3_xy(c["h3"]))
    old = sum(cleared.get(y, 0) for y in (year - 5, year - 4, year - 3))
    f["frontier_km"] = _distance_to(pts, f["recent_cleared_frac"].to_numpy() > 0.01)
    f["old_frontier_km"] = _distance_to(pts, old / area > 0.01)
    f["x_old_frontier"] = np.log1p(f["old_frontier_km"])

    f["x_frontier"] = np.log1p(f["frontier_km"])
    f["x_road"] = np.log1p(c["road_km"].to_numpy())
    f["x_forest"] = f["forest_frac"]
    f["x_indigenous"] = np.clip(c["indigenous_ha"].to_numpy() / area, 0, 1)
    f["x_public_pa"] = np.clip(c["public_pa_ha"].to_numpy() / area, 0, 1)

    # Evidence.
    regs = c["car_registered_years"].apply(_as_list)
    claims = regs.apply(lambda ys: sum(1 for y in ys if y <= year)).to_numpy()
    public = (f["x_indigenous"] + f["x_public_pa"]).to_numpy() > 0.5
    f["y_claim_on_public"] = (claims > 0) & public
    f["m_claim_on_public"] = public  # only established where the land is public
    f["y_overlapping_claims"] = claims >= 2
    f["m_overlapping_claims"] = True
    f["y_recent_clearing"] = recent > 1.0
    f["m_recent_clearing"] = forest_frac(year - 3) > 0.05  # nothing left to clear = no info
    emb_years = c["embargo_years"].apply(_as_list)
    f["y_embargo"] = emb_years.apply(lambda ys: any(year - 4 <= y <= year for y in ys)).to_numpy()
    f["m_embargo"] = True
    # Long-standing use: the claim covers land that was already cleared before 2008.
    # Grabs mostly claim standing forest, so this points away from a grab.
    old_use = (c["before_2008_ha"].to_numpy() + cleared.get(FIRST_PRODES_YEAR, 0)) / area
    f["y_established_use"] = (claims > 0) & (old_use > 0.5)
    f["m_established_use"] = claims > 0
    if with_status:
        statuses = c["car_statuses"].apply(_as_list)
        f["y_car_status"] = statuses.apply(lambda st: any(x in ("CA", "SU") for x in st))
        f["m_car_status"] = statuses.apply(bool)
    f["w_town"] = np.log1p(c["town_km"].to_numpy())
    f["w_road"] = f["x_road"]

    nxt = f"cleared_{year + 1}_ha"
    f["cleared_next"] = (c[nxt].to_numpy() > 1.0).astype(float) if nxt in c else np.nan
    f["at_risk"] = f["forest_frac"] > 0.05
    for col in f.columns:
        if col.startswith(("y_", "m_")):
            f[col] = f[col].astype(bool)
    return f


def _distance_to(pts: np.ndarray, mask: np.ndarray, default_km: float = 100.0) -> np.ndarray:
    if not mask.any():
        return np.full(len(pts), default_km)
    dist, _ = cKDTree(pts[mask]).query(pts, k=1)
    return dist / 1000


def h3_xy(ids: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    """Cell centres in metres (AREA_CRS), for fast nearest-neighbour queries."""
    from pyproj import Transformer

    lat, lng = np.array([h3.cell_to_latlng(i) for i in ids]).T
    return Transformer.from_crs(4326, AREA_CRS, always_xy=True).transform(lng, lat)


def years_held_out_labels(cells: pd.DataFrame, after: int) -> pd.DataFrame:
    """Known cases the backtest never saw: embargoes after ``after`` and CAR status now."""
    emb = cells["embargo_years"].apply(_as_list)
    statuses = cells["car_statuses"].apply(_as_list)
    had_before = emb.apply(lambda ys: any(y <= after for y in ys))
    return pd.DataFrame(
        {
            "h3": cells["h3"],
            "new_embargo": emb.apply(lambda ys: any(y > after for y in ys)) & ~had_before,
            "embargo_before": had_before,
            "car_cancelled": statuses.apply(lambda s: "CA" in s),
            "car_active": statuses.apply(lambda s: bool(s) and "CA" not in s and "SU" not in s),
        }
    )
