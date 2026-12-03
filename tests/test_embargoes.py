import datetime as dt

import pandas as pd

from tabush.geo import assert_crs, assert_valid
from tabush.ingest.embargoes import (
    COLUMNS,
    HOLDER_COLUMN,
    LAT,
    LON,
    WKT_COLUMN,
    hash_ids,
    normalise,
)

SNAPSHOT = dt.date(2026, 12, 3)


def row(**kw):
    base = {c: None for c in [*COLUMNS, HOLDER_COLUMN, WKT_COLUMN, LON, LAT]}
    base |= {
        "SEQ_TAD": "1",
        "COD_MUNICIPIO": "1507300",
        "SIT_CANCELADO": "N",
        "DAT_EMBARGO": "2020-05-01 10:00:00",
        "QTD_AREA_EMBARGADA": "71,5",
        HOLDER_COLUMN: "123.456.789-00",
    }
    return base | kw


def test_holder_is_hashed_and_names_are_not_kept():
    df = pd.DataFrame(
        [
            row(**{WKT_COLUMN: "POLYGON ((-52 -7, -51.9 -7, -51.9 -6.9, -52 -7))"}),
            row(SEQ_TAD="2", **{LON: "-52.0", LAT: "-6.5", "DAT_EMBARGO": "2925-09-25 15:10:00"}),
            row(SEQ_TAD="3"),  # no geometry at all: dropped
        ],
        dtype="string",
    )
    gdf = normalise(df, SNAPSHOT, b"salt")
    assert gdf["source_id"].tolist() == ["1", "2"]
    assert gdf["geometry_kind"].tolist() == ["polygon", "point"]
    assert gdf["embargoed_area_ha"].iloc[0] == 71.5
    assert pd.isna(gdf["embargoed_on"].iloc[1])  # year 2925 is a typo
    assert gdf["holder_hash"].iloc[0] == hash_ids(pd.Series(["12345678900"]), b"salt").iloc[0]
    assert HOLDER_COLUMN not in gdf.columns
    assert_crs(gdf)
    assert_valid(gdf)


def test_hash_depends_on_salt():
    s = pd.Series(["12345678900"])
    assert hash_ids(s, b"a").iloc[0] != hash_ids(s, b"b").iloc[0]
