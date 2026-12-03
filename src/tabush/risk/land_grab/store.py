"""Write a model run to PostGIS (h3-pg) and to GeoParquet, and serve it to Martin.

PostGIS is the source of truth. Each run gets a row in ``risk.model_runs`` (model
version, priors hash, input snapshot dates and SHA-256 hashes, metrics, parameter
summary) and one row per H3 cell in ``risk.land_grab_cells``, tagged with the run. The
function ``risk.land_grab_tiles(z, x, y)`` draws the latest run as vector tiles; Martin
publishes it at ``/land_grab_tiles/{z}/{x}/{y}``. At low zoom it shows parent cells
(res 6 or 7) with the mean and maximum of their children, so the whole municipality
can be seen at once; from zoom 10 the res-8 cells carry every evidence column.
"""

from __future__ import annotations

import io
import json
import os

import geopandas as gpd
import h3
import pandas as pd
import shapely

from tabush.geo import STORAGE_CRS

SCHEMA_SQL = """
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS h3;
CREATE EXTENSION IF NOT EXISTS h3_postgis CASCADE;
CREATE SCHEMA IF NOT EXISTS risk;

CREATE TABLE IF NOT EXISTS risk.model_runs (
    run_id         text PRIMARY KEY,
    model_version  text NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    municipalities text[] NOT NULL,
    feature_year   int NOT NULL,   -- evidence up to the end of this PRODES year
    forecast_year  int NOT NULL,   -- clearing forecast for this PRODES year
    priors         jsonb NOT NULL,
    inputs         jsonb NOT NULL, -- layer -> {snapshot_date, sha256}
    parameters     jsonb NOT NULL, -- posterior summary
    validation     jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS risk.land_grab_cells (
    run_id      text NOT NULL REFERENCES risk.model_runs ON DELETE CASCADE,
    h3          h3index NOT NULL,
    geom        geometry(Polygon, 4326) NOT NULL,
    p_prior     real, p_grab real, p_grab_lo real, p_grab_hi real,
    p_clear     real, p_clear_lo real, p_clear_hi real,
    cols        jsonb NOT NULL,  -- contributions, signals, coverage, context (flat)
    evidence    jsonb NOT NULL,  -- record ids behind each signal, for tracing a flag
    source      text NOT NULL,
    snapshot_date date NOT NULL,
    confidence  real NOT NULL,   -- 1 - width of the 90% interval
    PRIMARY KEY (run_id, h3)
);
CREATE INDEX IF NOT EXISTS land_grab_cells_geom ON risk.land_grab_cells USING gist (geom);

CREATE TABLE IF NOT EXISTS risk.land_grab_parents (
    run_id text NOT NULL REFERENCES risk.model_runs ON DELETE CASCADE,
    res int NOT NULL,
    h3 h3index NOT NULL,
    geom geometry(Polygon, 4326) NOT NULL,
    cells int, p_grab real, p_grab_max real, p_clear real, p_clear_max real,
    PRIMARY KEY (run_id, res, h3)
);
CREATE INDEX IF NOT EXISTS land_grab_parents_geom ON risk.land_grab_parents USING gist (geom);

CREATE OR REPLACE VIEW risk.latest_run AS
SELECT * FROM risk.model_runs ORDER BY created_at DESC LIMIT 1;

-- Vector tiles for Martin. Parents at low zoom keep the whole map light.
CREATE OR REPLACE FUNCTION risk.land_grab_tiles(z integer, x integer, y integer)
RETURNS bytea AS $$
DECLARE
  env geometry := ST_TileEnvelope(z, x, y);
  env4326 geometry := ST_Transform(ST_TileEnvelope(z, x, y, margin => 0.02), 4326);
  run text := (SELECT run_id FROM risk.latest_run);
  mvt bytea;
BEGIN
  IF z >= 10 THEN
    SELECT ST_AsMVT(t, 'land_grab', 4096, 'geom') INTO mvt FROM (
      SELECT ST_AsMVTGeom(ST_Transform(c.geom, 3857), env, 4096, 64, true) AS geom,
             c.h3::text AS h3, 8 AS res, c.p_prior, c.p_grab, c.p_grab_lo, c.p_grab_hi,
             c.p_clear, c.p_clear_lo, c.p_clear_hi, c.cols::text AS cols
      FROM risk.land_grab_cells c
      WHERE c.run_id = run AND c.geom && env4326
    ) t;
  ELSE
    SELECT ST_AsMVT(t, 'land_grab', 4096, 'geom') INTO mvt FROM (
      SELECT ST_AsMVTGeom(ST_Transform(p.geom, 3857), env, 4096, 64, true) AS geom,
             p.h3::text AS h3, p.res, p.cells, p.p_grab, p.p_grab_max, p.p_clear, p.p_clear_max
      FROM risk.land_grab_parents p
      WHERE p.run_id = run AND p.res = CASE WHEN z <= 7 THEN 6 ELSE 7 END
        AND p.geom && env4326
    ) t;
  END IF;
  RETURN mvt;
END
$$ LANGUAGE plpgsql STABLE PARALLEL SAFE;
COMMENT ON FUNCTION risk.land_grab_tiles IS
  'Land grab posterior and clearing forecast per H3 cell, latest model run (research preview)';
"""

CELL_COLUMNS = [
    "p_prior",
    "p_grab",
    "p_grab_lo",
    "p_grab_hi",
    "p_clear",
    "p_clear_lo",
    "p_clear_hi",
]


def database_url() -> str | None:
    url = os.environ.get("POSTGIS_URL")
    return url.replace("postgresql+psycopg://", "postgresql://") if url else None


def cell_polygons(ids: pd.Series) -> list[shapely.Polygon]:
    return [shapely.Polygon([(lng, lat) for lat, lng in h3.cell_to_boundary(c)]) for c in ids]


def parents(cells: pd.DataFrame, res: int) -> pd.DataFrame:
    p = cells.assign(parent=[h3.cell_to_parent(c, res) for c in cells["h3"]])
    g = p.groupby("parent").agg(
        cells=("h3", "size"),
        p_grab=("p_grab", "mean"),
        p_grab_max=("p_grab", "max"),
        p_clear=("p_clear", "mean"),
        p_clear_max=("p_clear", "max"),
    )
    return g.reset_index().rename(columns={"parent": "h3"}).assign(res=res)


def to_geoparquet(cells: pd.DataFrame, path) -> gpd.GeoDataFrame:
    gdf = gpd.GeoDataFrame(cells, geometry=cell_polygons(cells["h3"]), crs=4326)
    gdf = gdf.to_crs(STORAGE_CRS)
    path.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_parquet(path)
    return gdf


def write_run(run: dict, cells: pd.DataFrame, url: str | None = None) -> bool:
    """Insert a run and its cells. Returns False (and writes nothing) without a database."""
    url = url or database_url()
    if not url:
        return False
    import psycopg

    with psycopg.connect(url) as conn:
        conn.execute(SCHEMA_SQL)
        conn.execute(
            """INSERT INTO risk.model_runs (run_id, model_version, municipalities, feature_year,
                 forecast_year, priors, inputs, parameters, validation)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (run_id) DO NOTHING""",
            (
                run["run_id"],
                run["model_version"],
                run["municipalities"],
                run["feature_year"],
                run["forecast_year"],
                json.dumps(run["priors"]),
                json.dumps(run["inputs"]),
                json.dumps(run["parameters"]),
                json.dumps(run["validation"]),
            ),
        )
        conn.execute("DELETE FROM risk.land_grab_cells WHERE run_id = %s", (run["run_id"],))
        conn.execute("DELETE FROM risk.land_grab_parents WHERE run_id = %s", (run["run_id"],))
        _copy_cells(conn, run, cells)
        for res in (6, 7):
            _copy_parents(conn, run["run_id"], parents(cells, res))
    return True


def _copy_cells(conn, run: dict, cells: pd.DataFrame) -> None:
    flat = [c for c in cells.columns if c not in CELL_COLUMNS + ["h3", "evidence"]]
    buf = io.StringIO()
    for row in cells.itertuples(index=False):
        r = row._asdict()
        cols = {k: _jsonable(r[k]) for k in flat}
        vals = [run["run_id"], r["h3"], *[_num(r[k]) for k in CELL_COLUMNS]]
        vals += [json.dumps(cols), json.dumps(r["evidence"]), "tabush land grab model"]
        vals += [run["snapshot_date"], round(1 - (r["p_grab_hi"] - r["p_grab_lo"]), 4)]
        buf.write("\t".join(_tsv(v) for v in vals) + "\n")
    buf.seek(0)
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE _cells (LIKE risk.land_grab_cells) ON COMMIT DROP")
        cur.execute("ALTER TABLE _cells ALTER COLUMN geom DROP NOT NULL")
        cols = ["run_id", "h3", *CELL_COLUMNS, "cols", "evidence", "source"]
        cols += ["snapshot_date", "confidence"]
        with cur.copy(f"COPY _cells ({', '.join(cols)}) FROM STDIN") as copy:
            copy.write(buf.read())
        cur.execute(
            "INSERT INTO risk.land_grab_cells SELECT run_id, h3, "
            "h3_cell_to_boundary_geometry(h3), " + ", ".join(cols[2:]) + " FROM _cells"
        )


def _copy_parents(conn, run_id: str, p: pd.DataFrame) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO risk.land_grab_parents
               (run_id, res, h3, geom, cells, p_grab, p_grab_max, p_clear, p_clear_max)
               VALUES (%s, %s, %s::h3index, h3_cell_to_boundary_geometry(%s::h3index),
                       %s, %s, %s, %s, %s)""",
            [
                (run_id, int(r.res), r.h3, r.h3, int(r.cells), *map(float, r[3:7]))
                for r in p[
                    ["res", "h3", "cells", "p_grab", "p_grab_max", "p_clear", "p_clear_max"]
                ].itertuples(index=False)
            ],
        )


def _num(v):
    return None if v is None or pd.isna(v) else float(v)


def _jsonable(v):
    if hasattr(v, "item"):
        v = v.item()
    if isinstance(v, float) and pd.isna(v):
        return None
    return round(v, 4) if isinstance(v, float) else v


def _tsv(v) -> str:
    if v is None:
        return r"\N"
    return str(v).replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n")
