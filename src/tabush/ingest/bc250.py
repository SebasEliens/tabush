"""Roads and towns from IBGE's 1:250,000 base map (BC250, 2017 edition).

Roads open access to public land and towns are where enforcement (IBAMA, police) is
based, so both enter the land grab model (:mod:`tabush.risk.land_grab`): distance to
road as a driver of grabs, distance to town as a driver of whether an infraction is
*detected*. The 2017 edition predates the model's backtest years, so it cannot leak
information from them. OpenStreetMap is more current but its Overpass API was not
reachable from our runner; it is the obvious upgrade.

Run::

    uv run python -m tabush.ingest.bc250 --municipio 1507300

Outputs (under ``data/``, gitignored):

- ``raw/bc250/<date>/<municipio>/<kind>.geojson``: WFS responses, untouched
- ``derived/roads/<date>/roads.parquet`` and ``derived/places/<date>/places.parquet``
"""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

import geopandas as gpd
import pandas as pd

from tabush.geo import STORAGE_CRS, assert_crs, assert_valid
from tabush.ingest import common
from tabush.ingest.car import municipality_bbox

SOURCE_LABEL = "IBGE BC250 (2017)"
WFS_URL = "https://geoservicos.ibge.gov.br/geoserver/ows"

# layer -> {kind: IBGE type name}
LAYERS = {
    "roads": {"road": "CCAR:BC250_2017_Trecho_Rodoviario_L"},
    "places": {
        "city": "CCAR:BC250_2017_Cidade_P",
        "village": "CCAR:BC250_2017_Vila_P",
        "rural_cluster": "CCAR:BC250_2017_Aglomerado_Rural_Isolado_P",
    },
}


def wfs_params(type_name: str, bbox: tuple[float, float, float, float]) -> dict:
    minx, miny, maxx, maxy = bbox
    return {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": type_name,
        "outputFormat": "application/json",
        "BBOX": f"{miny},{minx},{maxy},{maxx},urn:ogc:def:crs:EPSG::4674",
    }


def read(path: Path, kind: str) -> gpd.GeoDataFrame:
    gdf = gpd.read_file(path)
    if gdf.crs is None:
        gdf = gdf.set_crs(4674)
    gdf["kind"] = kind
    gdf["source_id"] = gdf["id"].astype(str) if "id" in gdf else gdf.index.astype(str)
    gdf["name"] = gdf["nome"] if "nome" in gdf else pd.NA
    return gdf[["source_id", "kind", "name", "geometry"]]


def run(municipios: list[str], snapshot: dt.date | None = None):
    snapshot = snapshot or dt.date.today()
    raw_root = common.data_dir() / "raw" / "bc250" / snapshot.isoformat()
    out = {}
    for layer, kinds in LAYERS.items():
        frames = []
        for m in municipios:
            bbox = municipality_bbox(m)
            for kind, type_name in kinds.items():
                dest = raw_root / m / f"{kind}.geojson"
                if not dest.exists():
                    url = f"{WFS_URL}?" + "&".join(
                        f"{k}={v}" for k, v in wfs_params(type_name, bbox).items()
                    )
                    common.download(url, dest)
                frames.append(read(dest, kind))
        gdf = pd.concat(frames, ignore_index=True).drop_duplicates(["kind", "source_id"])
        gdf = gpd.GeoDataFrame(gdf, geometry="geometry").to_crs(STORAGE_CRS)
        gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty].reset_index(drop=True)
        gdf["source"] = SOURCE_LABEL
        gdf["snapshot_date"] = snapshot.isoformat()
        assert_crs(gdf)
        assert_valid(gdf)
        path = common.snapshot_path(layer, snapshot.isoformat())
        path.parent.mkdir(parents=True, exist_ok=True)
        gdf.to_parquet(path)
        print(f"{layer}: {gdf['kind'].value_counts().to_dict()} -> {path}")
        out[layer] = gdf
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--municipio", action="append", required=True, help="IBGE code; repeatable")
    p.add_argument("--snapshot-date", type=dt.date.fromisoformat, help="default: today")
    a = p.parse_args()
    run(a.municipio, a.snapshot_date)


if __name__ == "__main__":
    main()
