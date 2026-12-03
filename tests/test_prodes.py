import datetime as dt
import json

from shapely.geometry import box, mapping

from tabush.geo import assert_crs, assert_valid
from tabush.ingest.prodes import OUTPUT_COLUMNS, normalise, read_pages, wfs_params

SNAPSHOT = dt.date(2026, 12, 3)


def page(tmp_path, name, features):
    p = tmp_path / name
    p.write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    return p


def test_wfs_params_uses_lat_lon_axis_order():
    params = wfs_params("prodes-amazon-nb:yearly_deforestation_biome", (-53, -8, -51, -6), 0)
    assert params["BBOX"].startswith("-8,-53,-6,-51")
    assert params["sortBy"] == "fid"


def test_normalise_yearly_and_accumulated(tmp_path):
    yearly = [
        {
            "type": "Feature",
            "id": "y.1",
            "geometry": mapping(box(-52, -7, -51.99, -6.99)),
            "properties": {"year": 2020, "image_date": "2020-07-30", "def_cloud": 0},
        },
    ]
    before = [
        {
            "type": "Feature",
            "id": "a.1",
            "geometry": mapping(box(-52.1, -7, -52.09, -6.99)),
            "properties": {},
        },
    ]
    raw = read_pages([page(tmp_path, "y.geojson", yearly)], "yearly")
    raw2 = read_pages([page(tmp_path, "a.geojson", before)], "before_2008")
    import pandas as pd

    gdf = normalise(
        pd.concat([raw, raw2], ignore_index=True).set_crs(4674, allow_override=True), SNAPSHOT
    )
    assert list(gdf.columns) == [*OUTPUT_COLUMNS, "geometry"]
    assert gdf.set_index("source_id")["year"].to_dict() == {"y.1": 2020, "a.1": 2007}
    assert (gdf["area_ha"] > 100).all()  # 0.01° square at 7°S is ~120 ha
    assert_crs(gdf)
    assert_valid(gdf)
