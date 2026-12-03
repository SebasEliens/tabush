import numpy as np
import pandas as pd
import pytest

from tabush.risk.land_grab import cells as C
from tabush.risk.land_grab import model as M
from tabush.risk.land_grab import store
from tabush.risk.land_grab import validate as V

H3 = ["888148b707fffff", "88814d2869fffff", "88814d2b13fffff", "88814d2b17fffff"]


@pytest.fixture
def cells():
    n = len(H3)
    df = pd.DataFrame(
        {
            "h3": H3,
            "block": ["85814d2bfffffff"] * n,
            "area_ha": [74.0] * n,
            "no_forest_ha": [0.0, 0.0, 74.0, 0.0],
            "water_ha": [0.0] * n,
            "before_2008_ha": [0.0, 0.0, 0.0, 60.0],
            "indigenous_ha": [74.0, 0.0, 0.0, 0.0],
            "public_pa_ha": [0.0] * n,
            "road_km": [1.0, 5.0, 10.0, 2.0],
            "town_km": [20.0, 50.0, 80.0, 5.0],
            "car_registered_years": [[2016], [2016, 2021], [], [2015]],
            "car_statuses": [["AT"], ["CA", "AT"], [], ["AT"]],
            "embargo_years": [[2019], [], [], [2025]],
        }
    )
    for y in range(2008, 2023):
        df[f"cleared_{y}_ha"] = 0.0
    df.loc[0, "cleared_2019_ha"] = 10.0
    df.loc[1, "cleared_2021_ha"] = 20.0
    return df


def test_features_only_use_what_was_known(cells):
    f = C.features_at(cells, 2019)
    # The 2021 registration and the 2025 embargo are in the future at the end of 2019.
    assert f["y_overlapping_claims"].tolist() == [False, False, False, False]
    assert f["y_embargo"].tolist() == [True, False, False, False]
    assert f["y_recent_clearing"].tolist() == [True, False, False, False]
    # Claim on indigenous land: only established where the land is public.
    assert f["m_claim_on_public"].tolist() == [True, False, False, False]
    assert f["y_claim_on_public"].tolist() == [True, False, False, False]
    # Never-forest cell: nothing to clear, so clearing is not evidence and not at risk.
    assert not f.loc[2, "m_recent_clearing"] and not f.loc[2, "at_risk"]
    # Land in use before 2008 under a claim points away from a grab.
    assert f["y_established_use"].tolist() == [False, False, False, True]
    assert f["cleared_next"].tolist() == [0.0, 0.0, 0.0, 0.0]
    f21 = C.features_at(cells, 2021)
    assert f21["y_overlapping_claims"].tolist() == [False, True, False, False]
    assert np.isnan(C.features_at(cells, 2022)["cleared_next"]).all()  # not published yet


def test_status_evidence_only_when_asked(cells):
    assert "y_car_status" not in C.features_at(cells, 2021)
    f = C.features_at(cells, 2021, with_status=True)
    assert f["y_car_status"].tolist() == [False, True, False, False]
    assert f["m_car_status"].tolist() == [True, True, False, True]


def fake_fit(f: pd.DataFrame, evidence: list[str]) -> M.Fit:
    S, K = 4, len(evidence)
    scale = M.Standardiser().fit(f, sorted(set(M.DRIVERS + M.CLEARING_DRIVERS + ["w_town"])))
    draws = {
        "mu": np.full(S, -2.0),
        "alpha_block": np.full((S, 1), -2.0),
        "beta": np.zeros((S, len(M.DRIVERS))),
        "s": np.full((S, K), 0.5),
        "f": np.full((S, K), 0.05),
        "delta0": np.full(S, -3.0),
        "delta_z": np.full(S, 1.0),
        "eta": np.zeros((S, len(M.CLEARING_DRIVERS))),
        "gamma0_embargo": np.zeros(S),
        "gamma_embargo": np.full((S, 1), -1.0),
    }
    return M.Fit(evidence, ["85814d2bfffffff"], scale, draws, pd.DataFrame(), len(f))


def test_unobserved_is_not_clean(cells):
    f = C.features_at(cells, 2019)
    fit = fake_fit(f, list(M.EVIDENCE_PRIORS))
    sc = M.score(fit, f)
    # A recorded signal raises the odds; a signal that can't exist there moves nothing.
    assert sc.loc[0, "llr_embargo"] > 0
    assert sc.loc[2, "llr_recent_clearing"] == 0
    assert sc.loc[1, "llr_claim_on_public"] == 0
    # No embargo counts for less where detection is low (far from town).
    assert sc.loc[2, "detect_embargo"] < sc.loc[3, "detect_embargo"]
    assert abs(sc.loc[2, "llr_embargo"]) < abs(sc.loc[3, "llr_embargo"])
    assert (sc["p_grab_lo"] <= sc["p_grab"]).all() and (sc["p_grab"] <= sc["p_grab_hi"]).all()
    assert sc.loc[2, "p_clear"] == 0  # nothing left to clear


def test_metrics_and_calibration():
    y = np.array([0, 0, 1, 1, 0, 1, 0, 0, 0, 1])
    p = np.linspace(0, 1, 10)
    m = V.metrics(y, p)
    assert 0 <= m["auc"] <= 1 and m["positives"] == 4
    assert len(V.calibration(y, p, bins=5)) == 5


def test_parents_aggregate_children():
    df = pd.DataFrame({"h3": H3, "p_grab": [0.1, 0.9, 0.5, 0.3], "p_clear": [0.0, 0.2, 0.1, 0.1]})
    p = store.parents(df, 5)
    assert p["cells"].sum() == 4
    assert set(p.columns) >= {"h3", "res", "p_grab", "p_grab_max"}


def test_priors_hash_changes_with_evidence():
    a = M.priors_hash(list(M.EVIDENCE_PRIORS))
    b = M.priors_hash([*M.EVIDENCE_PRIORS, "car_status"])
    assert a != b and len(a) == 12
