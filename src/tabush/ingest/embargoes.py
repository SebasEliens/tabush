"""IBAMA environmental embargoes (termos de embargo): download, pseudonymise, snapshot.

An embargo is IBAMA's administrative order to stop use of an area after an
environmental infraction, usually illegal clearing. In the land grab model
(:mod:`tabush.risk.land_grab`) an embargo is *evidence* whose chance of being recorded
depends on enforcement reaching the place. It is never treated as ground truth.

The source is IBAMA's open data portal (``dadosabertos.ibama.gov.br``, dataset
"Fiscalização - Termo de Embargo"), one national CSV refreshed daily. Each row carries
the embargoed polygon (WKT) when one was drawn, otherwise the point where the notice
was issued.

Privacy (LGPD): the file names the embargoed person or company and their CPF/CNPJ.
Names, property names and free-text descriptions are dropped at ingestion. The CPF/CNPJ
is kept only as a salted SHA-256 (``holder_hash``), so the graph can link records of the
same holder without storing who they are. The salt comes from ``TABUSH_ID_SALT``; without
it a random salt is created once in ``data/secrets/id_salt`` (gitignored).

Run::

    uv run python -m tabush.ingest.embargoes --municipio 1507300

Outputs (all under ``data/``, which is gitignored):

- ``raw/embargoes/<date>/termo_de_embargo.csv``: the national file, untouched
- ``derived/embargoes/<date>/embargoes.parquet``: GeoParquet snapshot of the municipalities
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import os
import secrets
from pathlib import Path

import geopandas as gpd
import pandas as pd
import shapely

from tabush.geo import STORAGE_CRS, assert_crs, assert_valid
from tabush.ingest import common

LAYER = "embargoes"
SOURCE_LABEL = "IBAMA termos de embargo"
CSV_URL = (
    "https://stibamadadosabertosprd.blob.core.windows.net/dados-abertos/dados/"
    "TERMOS_DE_EMBARGO/TERMO_EMBARGO/termo_de_embargo.csv"
)

# Source column -> our column. Names, CPF/CNPJ in clear and free text are not kept.
COLUMNS = {
    "SEQ_TAD": "source_id",
    "NUM_TAD": "notice_number",
    "DAT_EMBARGO": "embargoed_on",
    "SIT_CANCELADO": "cancelled",
    "SIT_DESEMBARGO": "lifted",
    "DAT_DESEMBARGO": "lifted_on",
    "COD_MUNICIPIO": "municipality_code",
    "MUNICIPIO": "municipality",
    "DETER_PRODES": "satellite_alert",
    "QTD_AREA_EMBARGADA": "embargoed_area_ha",
    "TIPO_AREA": "area_type",
    "OPERACAO": "operation",
    "UNID_CONTROLE": "office",
}
HOLDER_COLUMN = "CPF_CNPJ_EMBARGADO"
WKT_COLUMN = "GEOM_AREA_EMBARGADA"
LON, LAT = "NUM_LONGITUDE_TAD", "NUM_LATITUDE_TAD"

OUTPUT_COLUMNS = [
    "source_id",
    "notice_number",
    "embargoed_on",
    "year",
    "cancelled",
    "lifted",
    "lifted_on",
    "municipality_code",
    "municipality",
    "satellite_alert",
    "embargoed_area_ha",
    "area_type",
    "operation",
    "office",
    "holder_hash",
    "geometry_kind",
    "source",
    "snapshot_date",
]


def id_salt() -> bytes:
    """Secret salt for pseudonymising CPF/CNPJ. An unsalted hash of an 11-digit CPF can be
    reversed by brute force, so a salt is required."""
    if salt := os.environ.get("TABUSH_ID_SALT"):
        return salt.encode()
    path = common.data_dir() / "secrets" / "id_salt"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32))
    return path.read_text().strip().encode()


def hash_ids(ids: pd.Series, salt: bytes) -> pd.Series:
    """Salted SHA-256 of the digits of each CPF/CNPJ; empty values stay missing."""
    digits = ids.astype("string").str.replace(r"\D", "", regex=True)
    return digits.map(
        lambda d: (
            hashlib.sha256(salt + d.encode()).hexdigest() if isinstance(d, str) and d else pd.NA
        )
    ).astype("string")


def parse_dates(s: pd.Series, snapshot: dt.date) -> pd.Series:
    """Embargo dates; typing errors such as year 2925 or 2090 become missing."""
    d = pd.to_datetime(s, errors="coerce", format="%Y-%m-%d %H:%M:%S")
    return d.where((d.dt.year >= 1990) & (d < pd.Timestamp(snapshot) + pd.Timedelta(days=1)))


def decimal(s: pd.Series) -> pd.Series:
    """Brazilian decimal comma -> float."""
    return pd.to_numeric(s.astype("string").str.replace(",", ".", regex=False), errors="coerce")


def read_csv(path: Path, municipios: list[str]) -> pd.DataFrame:
    cols = [*COLUMNS, HOLDER_COLUMN, WKT_COLUMN, LON, LAT]
    df = pd.read_csv(
        path, sep=";", dtype="string", usecols=cols, encoding="utf-8-sig", on_bad_lines="warn"
    )
    return df[df["COD_MUNICIPIO"].isin(municipios)].reset_index(drop=True)


def geometries(df: pd.DataFrame) -> tuple[gpd.GeoSeries, pd.Series]:
    """The embargoed polygon when drawn, else the notice's point; and which one it is."""
    wkt = [w if isinstance(w, str) and w.strip() else None for w in df[WKT_COLUMN].tolist()]
    polys = shapely.from_wkt(wkt, on_invalid="ignore")
    lon, lat = decimal(df[LON]).to_numpy(), decimal(df[LAT]).to_numpy()
    geom, kind = [], []
    for poly, x, y in zip(polys, lon, lat, strict=True):
        if poly is not None and not poly.is_empty:
            geom.append(poly if poly.is_valid else shapely.make_valid(poly))
            kind.append("polygon")
        elif x == x and y == y and -75 < x < -30 and -35 < y < 6:  # not NaN, inside Brazil
            geom.append(shapely.Point(x, y))
            kind.append("point")
        else:
            geom.append(None)
            kind.append("none")
    kind = pd.Series(kind, index=df.index)
    return gpd.GeoSeries(geom, index=df.index, crs=4674), kind


def normalise(df: pd.DataFrame, snapshot: dt.date, salt: bytes) -> gpd.GeoDataFrame:
    geom, kind = geometries(df)
    out = df[list(COLUMNS)].rename(columns=COLUMNS)
    out["embargoed_on"] = parse_dates(out["embargoed_on"], snapshot)
    out["year"] = out["embargoed_on"].dt.year.astype("Int64")
    out["embargoed_on"] = out["embargoed_on"].dt.strftime("%Y-%m-%d")
    out["lifted_on"] = parse_dates(out["lifted_on"], snapshot).dt.strftime("%Y-%m-%d")
    out["cancelled"] = out["cancelled"].eq("S")
    out["lifted"] = out["lifted"].fillna("").str.len() > 0
    out["embargoed_area_ha"] = decimal(out["embargoed_area_ha"])
    out["holder_hash"] = hash_ids(df[HOLDER_COLUMN], salt)
    out["geometry_kind"] = kind
    out["source"] = SOURCE_LABEL
    out["snapshot_date"] = snapshot.isoformat()
    gdf = gpd.GeoDataFrame(out, geometry=geom, crs=4674).to_crs(STORAGE_CRS)
    gdf = gdf[gdf["geometry_kind"] != "none"]
    gdf = gdf.drop_duplicates("source_id")[[*OUTPUT_COLUMNS, "geometry"]].reset_index(drop=True)

    assert_crs(gdf)
    assert_valid(gdf)
    assert {"source", "snapshot_date"} <= set(gdf.columns)
    assert HOLDER_COLUMN not in gdf.columns
    return gdf


def run(municipios: list[str], snapshot: dt.date | None = None, csv: Path | None = None):
    snapshot = snapshot or dt.date.today()
    if csv is None:
        csv = (
            common.data_dir() / "raw" / "embargoes" / snapshot.isoformat() / "termo_de_embargo.csv"
        )
        if not csv.exists():
            common.download(CSV_URL, csv, timeout=1800)
    gdf = normalise(read_csv(csv, municipios), snapshot, id_salt())
    out = common.snapshot_path(LAYER, snapshot.isoformat())
    out.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_parquet(out)
    print(f"{len(gdf)} embargoes in {len(municipios)} municipalities, snapshot {snapshot}")
    print(f"  geometry: {gdf['geometry_kind'].value_counts().to_dict()}\n  {out}")
    return gdf


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--municipio", action="append", required=True, help="IBGE code; repeatable")
    p.add_argument("--snapshot-date", type=dt.date.fromisoformat, help="default: today")
    p.add_argument("--csv", type=Path, help="use an already downloaded national CSV")
    a = p.parse_args()
    run(a.municipio, a.snapshot_date, a.csv)


if __name__ == "__main__":
    main()
