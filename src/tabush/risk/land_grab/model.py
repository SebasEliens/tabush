"""Hierarchical Bayesian model of land grabs with a detection layer, plus a clearing forecast.

Design: ``docs/research/land-grab-bayesian-model.md``. For every H3 cell *i*:

- hidden state z_i = 1 if the land is being grabbed (grilagem);
- **prior from causes**: logit P(z_i=1) = α_block(i) + β·x_i, with block effects
  α_b ~ Normal(μ, σ_b) over H3 res-5 parents (partial pooling: a data-poor cell is pulled
  towards its neighbourhood and keeps a wide interval);
- **evidence with detection**: each signal k is recorded with probability d_ik·s_k if
  grabbed and d_ik·f_k if not (f_k = r_k·s_k < s_k). For embargoes,
  d_i = logistic(γ0 + γ·w_i) depends on enforcement reach (distance to town), so "no
  embargo" far from any office counts for little. Where a signal cannot exist (mask 0),
  it is left out of the likelihood: not covered is never read as clean;
- **clearing next year**: logit q = δ0 + δ_z·z + η·x_c, δ_z > 0. PRODES publishes the
  answer every year, which ties the hidden state to something verifiable.

z is marginalised analytically, so NUTS samples only continuous parameters. Per-cell
posteriors are computed afterwards from posterior draws, which gives each cell a mean,
a 90% credible interval and the log-odds contribution of every driver and signal.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import pymc as pm
import pytensor.tensor as pt
from scipy.special import expit, log_expit

MODEL_VERSION = "land-grab-0.1.0"

DRIVERS = ["x_old_frontier", "x_road", "x_forest", "x_indigenous", "x_public_pa"]
CLEARING_DRIVERS = ["x_frontier", "x_forest", "recent_cleared_frac", "x_road"]
DETECTION = {"embargo": ["w_town"]}  # evidence -> detection covariates; others always seen

# Prior beliefs per evidence type: s ~ Beta(*s) is how often a grab produces the signal,
# r ~ Beta(*r) the false-alarm rate as a share of s (f = r·s). They are informative on
# purpose: a latent-class model with flat priors lets z collapse onto whichever signal
# is sharpest (here: "was just cleared"), which is not what z means. Legal clearing and
# honest overlapping claims exist, so f is kept well above zero. Published with each run.
EVIDENCE_PRIORS = {
    "claim_on_public": {"s": (4, 6), "r": (2, 18)},
    "overlapping_claims": {"s": (3, 7), "r": (3, 12)},
    "recent_clearing": {"s": (6, 4), "r": (3, 12)},
    "embargo": {"s": (3, 7), "r": (2, 18)},
    # Points away from a grab: for this one the first prior is on f, the rate without a
    # grab, and r scales it down for grabbed land (s = r·f).
    "established_use": {"s": (4, 6), "r": (3, 9)},
}
NEGATIVE_EVIDENCE = {"established_use"}
OPTIONAL_EVIDENCE = {"car_status": {"s": (4, 6), "r": (3, 9)}}  # current runs only

LABELS = {
    "x_old_frontier": "Distance to the 3–5 year old frontier",
    "x_frontier": "Distance to recent clearing",
    "x_road": "Distance to road",
    "x_forest": "Forest left",
    "x_indigenous": "Indigenous land",
    "x_public_pa": "Public protected area",
    "claim_on_public": "Private CAR claim on public land",
    "overlapping_claims": "Two or more CAR claims overlap",
    "recent_clearing": "Cleared in the last 3 years (PRODES)",
    "embargo": "IBAMA embargo in the last 5 years",
    "car_status": "CAR cancelled or suspended",
    "established_use": "Claimed land already cleared by 2008 (Forest Code cut-off)",
}


def _log_sigmoid(x):
    return -pt.softplus(-x)


def priors(evidence: list[str]) -> dict:
    ev = {**EVIDENCE_PRIORS, **OPTIONAL_EVIDENCE}
    return {
        "mu": "Normal(-2.5, 1)",
        "sigma_block": "HalfNormal(1)",
        "beta": "Normal(0, 1) on standardised drivers",
        "gamma0": "Normal(0, 1.5)",
        "gamma": "-HalfNormal(1): detection falls with distance to town",
        "delta0": "Normal(-3, 2)",
        "delta_z": "HalfNormal(2)",
        "eta": "Normal(0, 1)",
        "evidence": {k: ev[k] for k in evidence},
    }


def priors_hash(evidence: list[str]) -> str:
    return hashlib.sha256(json.dumps(priors(evidence), sort_keys=True).encode()).hexdigest()[:12]


@dataclass
class Standardiser:
    mean: dict[str, float] = field(default_factory=dict)
    std: dict[str, float] = field(default_factory=dict)

    def fit(self, df: pd.DataFrame, cols: list[str]) -> Standardiser:
        for c in cols:
            self.mean[c] = float(df[c].mean())
            self.std[c] = float(df[c].std()) or 1.0
        return self

    def __call__(self, df: pd.DataFrame, cols: list[str]) -> np.ndarray:
        return np.column_stack([(df[c] - self.mean[c]) / self.std[c] for c in cols])


@dataclass
class Fit:
    evidence: list[str]
    blocks: list[str]
    scale: Standardiser
    draws: dict[str, np.ndarray]  # parameter -> (S, ...) posterior draws
    summary: pd.DataFrame
    n_cells: int

    @property
    def version(self) -> str:
        return f"{MODEL_VERSION}+{priors_hash(self.evidence)}"


def _arrays(f: pd.DataFrame, evidence: list[str], scale: Standardiser):
    Y = np.column_stack([f[f"y_{k}"].to_numpy(float) for k in evidence])
    M = np.column_stack([f[f"m_{k}"].to_numpy(float) for k in evidence])
    W = {k: scale(f, cols) for k, cols in DETECTION.items() if k in evidence}
    c = np.nan_to_num(f["cleared_next"].to_numpy(float))
    risk = (f["at_risk"] & f["cleared_next"].notna()).to_numpy(float)
    return scale(f, DRIVERS), scale(f, CLEARING_DRIVERS), Y, M, W, c, risk


def fit(
    train: pd.DataFrame,
    evidence: list[str] | None = None,
    n_fit: int = 20_000,
    draws: int = 500,
    tune: int = 500,
    chains: int = 2,
    seed: int = 8,
) -> Fit:
    """Fit on a random subsample of cells of one training year (features + next-year outcome)."""
    evidence = evidence or list(EVIDENCE_PRIORS)
    rng = np.random.default_rng(seed)
    sub = train.iloc[rng.choice(len(train), size=min(n_fit, len(train)), replace=False)]
    sub = sub.reset_index(drop=True)
    cols = DRIVERS + CLEARING_DRIVERS + [c for k in evidence for c in DETECTION.get(k, [])]
    scale = Standardiser().fit(train, sorted(set(cols)))
    X, Xc, Y, M, W, c, risk = _arrays(sub, evidence, scale)
    blocks = sorted(train["block"].unique())
    b_idx = pd.Categorical(sub["block"], categories=blocks).codes
    ev_prior = {**EVIDENCE_PRIORS, **OPTIONAL_EVIDENCE}

    with pm.Model():
        mu = pm.Normal("mu", -2.5, 1)
        sigma_b = pm.HalfNormal("sigma_block", 1)
        eps = pm.Normal("eps_block", 0, 1, shape=len(blocks))
        alpha = pm.Deterministic("alpha_block", mu + sigma_b * eps)
        beta = pm.Normal("beta", 0, 1, shape=len(DRIVERS))
        logit_p = alpha[b_idx] + pt.dot(X, beta)

        a = np.array([ev_prior[k]["s"][0] for k in evidence])
        b = np.array([ev_prior[k]["s"][1] for k in evidence])
        base = pm.Beta("base_rate", a, b, shape=len(evidence))
        ra = np.array([ev_prior[k]["r"][0] for k in evidence])
        rb = np.array([ev_prior[k]["r"][1] for k in evidence])
        r = pm.Beta("r", ra, rb, shape=len(evidence))
        # Signals that point *towards* a grab are rarer without one (f = r·s); signals
        # that point *away* (long-standing use) are rarer with one (s = r·f).
        neg = np.array([k in NEGATIVE_EVIDENCE for k in evidence])
        s = pm.Deterministic("s", pt.where(neg, r * base, base))
        f = pm.Deterministic("f", pt.where(neg, base, r * base))

        d_cols = []
        for k in evidence:
            if k in W:
                g0 = pm.Normal(f"gamma0_{k}", 0, 1.5)
                # Detection falls with distance from town (sign constrained, size learnt).
                g = pm.Deterministic(
                    f"gamma_{k}", -pm.HalfNormal(f"gamma_raw_{k}", 1, shape=W[k].shape[1])
                )
                d_cols.append(pm.math.sigmoid(g0 + pt.dot(W[k], g)))
            else:
                d_cols.append(pt.ones(len(sub)))
        d = pt.stack(d_cols, axis=1)

        def ev_loglik(rate):
            pr = pt.clip(d * rate[None, :], 1e-9, 1 - 1e-9)
            return (M * (Y * pt.log(pr) + (1 - Y) * pt.log1p(-pr))).sum(axis=1)

        delta0 = pm.Normal("delta0", -3, 2)
        delta_z = pm.HalfNormal("delta_z", 2)
        eta = pm.Normal("eta", 0, 1, shape=len(CLEARING_DRIVERS))
        lin_c = delta0 + pt.dot(Xc, eta)

        def clear_loglik(lin):
            return risk * (c * _log_sigmoid(lin) + (1 - c) * _log_sigmoid(-lin))

        l1 = _log_sigmoid(logit_p) + ev_loglik(s) + clear_loglik(lin_c + delta_z)
        l0 = _log_sigmoid(-logit_p) + ev_loglik(f) + clear_loglik(lin_c)
        pm.Potential("likelihood", pt.logaddexp(l1, l0).sum())

        idata = pm.sample(
            draws=draws,
            tune=tune,
            chains=chains,
            cores=chains,
            target_accept=0.9,
            random_seed=seed,
            progressbar=False,
        )

    import arviz as az

    names = ["mu", "sigma_block", "beta", "s", "f", "delta0", "delta_z", "eta"]
    ds = idata.posterior.to_dataset() if hasattr(idata.posterior, "to_dataset") else idata.posterior
    names += [v for v in ds.data_vars if v.startswith("gamma") and "_raw_" not in v]
    summary = az.summary(idata, var_names=names)
    post = ds.stack(sample=("chain", "draw"))
    out = {v: np.moveaxis(post[v].to_numpy(), -1, 0) for v in [*names, "alpha_block"]}
    return Fit(evidence, blocks, scale, out, summary, len(sub))


@dataclass
class CellPosterior:
    """Per-cell results, posterior mean and 90% interval, and contributions in log-odds."""

    table: pd.DataFrame


def _q(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    return x.mean(0), np.quantile(x, 0.05, axis=0), np.quantile(x, 0.95, axis=0)


def score(fit: Fit, f: pd.DataFrame, use_outcome: bool = False, n_draws: int = 200) -> pd.DataFrame:
    """Posterior grab probability and next-year clearing forecast for every cell in ``f``."""
    S = len(fit.draws["mu"])
    pick = np.linspace(0, S - 1, min(n_draws, S)).astype(int)
    D = {k: v[pick] for k, v in fit.draws.items()}
    X, Xc, Y, M, W, c, risk = _arrays(f, fit.evidence, fit.scale)
    b_idx = pd.Categorical(f["block"], categories=fit.blocks).codes
    # Cells in blocks unseen in training get the overall mean.
    alpha = np.where(
        b_idx[None, :] >= 0, D["alpha_block"][:, np.maximum(b_idx, 0)], D["mu"][:, None]
    )

    drivers = D["beta"][:, None, :] * X[None, :, :]  # (S, N, P)
    logit_prior = alpha + drivers.sum(-1)

    llr = np.zeros((len(pick), len(f), len(fit.evidence)))
    detect = {}
    for j, k in enumerate(fit.evidence):
        if k in W:
            d = expit(D[f"gamma0_{k}"][:, None] + (W[k] @ D[f"gamma_{k}"].T).T)
            detect[k] = d
        else:
            d = np.ones((len(pick), len(f)))
        p1 = np.clip(d * D["s"][:, j, None], 1e-9, 1 - 1e-9)
        p0 = np.clip(d * D["f"][:, j, None], 1e-9, 1 - 1e-9)
        y = Y[None, :, j]
        llr[:, :, j] = M[None, :, j] * np.where(
            y > 0, np.log(p1 / p0), np.log1p(-p1) - np.log1p(-p0)
        )

    lin_c = D["delta0"][:, None] + (Xc @ D["eta"].T).T  # (S, N)
    q1, q0 = expit(lin_c + D["delta_z"][:, None]), expit(lin_c)
    logit_post = logit_prior + llr.sum(-1)
    if use_outcome:
        lc1 = risk * (
            c * log_expit(lin_c + D["delta_z"][:, None])
            + (1 - c) * log_expit(-lin_c - D["delta_z"][:, None])
        )
        lc0 = risk * (c * log_expit(lin_c) + (1 - c) * log_expit(-lin_c))
        logit_post = logit_post + lc1 - lc0
    p_grab = expit(logit_post)
    p_clear = np.where(f["at_risk"].to_numpy()[None, :], p_grab * q1 + (1 - p_grab) * q0, 0.0)

    out = pd.DataFrame({"h3": f["h3"].to_numpy()})
    out["p_prior"] = expit(logit_prior).mean(0)
    out["p_grab"], out["p_grab_lo"], out["p_grab_hi"] = _q(p_grab)
    out["p_clear"], out["p_clear_lo"], out["p_clear_hi"] = _q(p_clear)
    out["block_effect"] = (alpha - D["mu"][:, None]).mean(0)
    for j, k in enumerate(DRIVERS):
        out[f"c_{k[2:]}"] = drivers[:, :, j].mean(0)
    for j, k in enumerate(fit.evidence):
        out[f"llr_{k}"] = llr[:, :, j].mean(0)
        out[f"y_{k}"] = Y[:, j].astype(bool)
        out[f"m_{k}"] = M[:, j].astype(bool)
    for k, d in detect.items():
        out[f"detect_{k}"] = d.mean(0)
    return out
