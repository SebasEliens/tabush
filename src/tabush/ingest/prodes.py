"""INPE PRODES yearly deforestation (Amazon biome): download, normalise and snapshot.

PRODES maps clear-cut loss of primary forest once a year from Landsat-class imagery,
with an August-to-July "PRODES year". It is the official Amazon deforestation figure,
and its yearly polygons are the outcome the land grab and deforestation model forecasts
(:mod:`tabush.risk.land_grab`). Because the answer is published every year, forecasts
can be backtested honestly.

Four layers of INPE's TerraBrasilis GeoServer (workspace ``prodes-amazon-nb``) are read
for each municipality's bounding box:

- ``yearly_deforestation_biome``: one polygon per patch cleared in a PRODES year (2008+)
- ``accumulated_deforestation_2007_biome``: everything cleared up to 2007
- ``no_forest_biome``: land that was never forest (savanna, campinarana, rock)
- ``hydrography_biome``: rivers and lakes

Together they say where forest was still standing at the start of any year, which is
what "can still be cleared" means.

The ``prodes-legal-amz`` workspace is the Legal Amazon cut of the same data; its WFS was
returning errors on 3 Dec 2026 (database being replaced by a new release), so the
biome cut is used. For São Félix do Xingu both cover the whole municipality.

Run::

    uv run python -m tabush.ingest.prodes --municipio 1507300

Outputs (all under ``data/``, which is gitignored):

- ``raw/prodes/<date>/<municipio>/<layer>/page-NNNN.geojson``: WFS pages, untouched
- ``derived/deforestation/<date>/deforestation.parquet``: GeoParquet snapshot, one row per
  polygon with ``kind`` (``yearly``, ``before_2008``, ``no_forest``, ``water``) and ``year``
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import geopandas as gpd
import pandas as pd
import requests
import shapely

from tabush.geo import STORAGE_CRS, area_ha, assert_crs, assert_valid
from tabush.ingest import common
from tabush.ingest.car import municipality_bbox

LAYER = "deforestation"
SOURCE_LABEL = "INPE PRODES Amazônia"
WFS_URL = "https://terrabrasilis.dpi.inpe.br/geoserver/ows"
PAGE_SIZE = 10_000

# Our kind -> TerraBrasilis layer.
LAYERS = {
    "yearly": "prodes-amazon-nb:yearly_deforestation_biome",
    "before_2008": "prodes-amazon-nb:accumulated_deforestation_2007_biome",
    "no_forest": "prodes-amazon-nb:no_forest_biome",
    "water": "prodes-amazon-nb:hydrography_biome",
}

OUTPUT_COLUMNS = [
    "source_id",
    "kind",
    "year",
    "image_date",
    "cloud_affected",
    "area_ha",
    "source",
    "snapshot_date",
]


def wfs_params(type_name: str, bbox: tuple[float, float, float, float], start: int) -> dict:
    minx, miny, maxx, maxy = bbox
    return {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": type_name,
        "outputFormat": "application/json",
        "count": PAGE_SIZE,
        "startIndex": start,
        "sortBy": "fid",  # stable order, so pages neither skip nor repeat records
        "BBOX": f"{miny},{minx},{maxy},{maxx},urn:ogc:def:crs:EPSG::4674",
    }


def download_layer(
    type_name: str, bbox: tuple[float, float, float, float], dest: Path, timeout: int = 600
) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    pages, start = [], 0
    while True:
        r = requests.get(WFS_URL, params=wfs_params(type_name, bbox, start), timeout=timeout)
        r.raise_for_status()
        if not r.headers.get("content-type", "").startswith("application/json"):
            raise RuntimeError(f"PRODES WFS error for {type_name}: {r.text[:500]}")
        page = dest / f"page-{start // PAGE_SIZE:04d}.geojson"
        page.write_bytes(r.content)
        pages.append(page)
        returned = r.json()["numberReturned"]
        start += returned
        if returned < PAGE_SIZE:
            return pages


def read_pages(pages: list[Path], kind: str) -> gpd.GeoDataFrame:
    frames = []
    for p in pages:
        features = json.loads(p.read_bytes())["features"]
        if features:
            gdf = gpd.GeoDataFrame.from_features(features, crs=4674)
            # Feature ids look like "yearly_deforestation_biome.<uuid>" and are stable.
            gdf["source_id"] = [f["id"] for f in features]
            frames.append(gdf)
    if not frames:
        return gpd.GeoDataFrame({"kind": []}, geometry=[], crs=4674)
    gdf = pd.concat(frames, ignore_index=True).drop_duplicates("source_id")
    gdf["kind"] = kind
    return gdf.reset_index(drop=True)


def normalise(raw: gpd.GeoDataFrame, snapshot_date: dt.date) -> gpd.GeoDataFrame:
    """One schema for all four layers, valid geometry, area and provenance."""
    if raw.crs is None:
        raise ValueError("PRODES: source has no CRS")
    gdf = raw.to_crs(STORAGE_CRS)
    gdf = gdf[gdf.geometry.notna()].copy()
    gdf["geometry"] = shapely.make_valid(
        gdf.geometry.values, method="structure", keep_collapsed=False
    )
    gdf = gdf[~gdf.geometry.is_empty].copy()

    year = pd.to_numeric(gdf.get("year"), errors="coerce") if "year" in gdf else None
    gdf["year"] = (year if year is not None else pd.Series(pd.NA, index=gdf.index)).astype("Int64")
    gdf.loc[gdf["kind"] == "before_2008", "year"] = 2007
    gdf["image_date"] = gdf["image_date"] if "image_date" in gdf else pd.NA
    gdf["image_date"] = gdf["image_date"].astype("string")
    cloud = gdf["def_cloud"] if "def_cloud" in gdf else pd.Series(0, index=gdf.index)
    gdf["cloud_affected"] = pd.to_numeric(cloud, errors="coerce").fillna(0).astype(int) > 0
    gdf["area_ha"] = area_ha(gdf).round(3)
    gdf["source"] = SOURCE_LABEL
    gdf["snapshot_date"] = snapshot_date.isoformat()
    gdf = gdf[[*OUTPUT_COLUMNS, "geometry"]].reset_index(drop=True)

    assert_crs(gdf)
    assert_valid(gdf)
    assert {"source", "snapshot_date"} <= set(gdf.columns)
    return gdf


def run(municipios: list[str], snapshot: dt.date | None = None, from_dir: Path | None = None):
    snapshot = snapshot or dt.date.today()
    raw_root = from_dir or common.data_dir() / "raw" / "prodes" / snapshot.isoformat()
    frames = []
    for m in municipios:
        bbox = municipality_bbox(m) if from_dir is None else None
        for kind, type_name in LAYERS.items():
            dest = raw_root / m / kind
            if from_dir is None:
                download_layer(type_name, bbox, dest)
            frames.append(read_pages(sorted(dest.glob("page-*.geojson")), kind))
    raw = pd.concat(frames, ignore_index=True).drop_duplicates("source_id")
    gdf = normalise(gpd.GeoDataFrame(raw, geometry="geometry", crs=4674), snapshot)

    out = common.snapshot_path(LAYER, snapshot.isoformat())
    out.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_parquet(out)
    years = gdf.loc[gdf["kind"] == "yearly", "year"]
    print(f"{len(gdf)} PRODES polygons, snapshot {snapshot}")
    print(f"  kinds: {gdf['kind'].value_counts().to_dict()}")
    print(f"  yearly deforestation {years.min()}–{years.max()}\n  {out}")
    return gdf


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--municipio", action="append", required=True, help="IBGE code; repeatable")
    p.add_argument("--snapshot-date", type=dt.date.fromisoformat, help="default: today")
    p.add_argument("--from-dir", type=Path, help="reuse raw pages from an earlier run")
    a = p.parse_args()
    run(a.municipio, a.snapshot_date, a.from_dir)


if __name__ == "__main__":
    main()
