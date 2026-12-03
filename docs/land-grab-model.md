# Land grab and deforestation model (prototype)

*Research preview, 3 Dec 2026. Design: [research/land-grab-bayesian-model.md](research/land-grab-bayesian-model.md). Code: `src/tabush/risk/land_grab/`. Pilot: São Félix do Xingu (PA), 100,134 H3 res-8 cells (~74 ha each).*

## What it does

For every H3 cell the model estimates the chance that the land is being illegally appropriated (*grilagem*) and the chance of new clear-cutting in the next PRODES year. Both come from one hierarchical Bayesian model (PyMC, NUTS) with a hidden "grab" state:

- **Causes set the prior**: distance to the clearing frontier of 3–5 years ago, distance to road, forest left, indigenous land, public protected area, plus a neighbourhood effect (H3 res-5 parents, partially pooled).
- **Evidence updates it**, each signal with its own hit rate *s* and false-alarm rate *f*: a private CAR claim on public land, two or more overlapping claims, clearing in the last three years (PRODES), an IBAMA embargo in the last five years, land already cleared by 2008 under a claim (points away from a grab), and, for the current run only, a CAR cancelled or suspended by the state.
- **Detection layer**: an embargo is recorded with probability *d·s*, where *d* falls with distance to town. "No embargo" far from any town barely counts; near town it is real reassurance. A signal that cannot exist in a cell (no public land, no forest left to clear, no claim) is left out, never read as clean.
- **Clearing next year** depends on the grab state plus frontier distance, forest left and recent clearing.

Each cell gets a posterior mean, a 90% credible interval and the contribution of each cause and signal in log-odds, which is what the map's evidence panel shows. Priors are informative on purpose (a latent-class model with flat priors let the grab state collapse onto "was just cleared"), and they are stored with each run (`priors` in `run.json` and `risk.model_runs`).

## Run it

```sh
docker compose up -d db martin                       # PostGIS + h3-pg, Martin
uv run python -m tabush.ingest.indigenous_lands
uv run python -m tabush.ingest.protected_areas
uv run python -m tabush.ingest.car --municipio 1507300
uv run python -m tabush.ingest.municipalities --municipio 1507300
uv run python -m tabush.ingest.prodes --municipio 1507300
uv run python -m tabush.ingest.embargoes --municipio 1507300   # ~200 MB national CSV
uv run python -m tabush.ingest.bc250 --municipio 1507300
uv run python -m tabush.risk.land_grab                         # ~30 min on 4 cores
```

Outputs: `data/derived/land_grab/<run_id>/cells.parquet` (GeoParquet) and `run.json` (version, priors, input snapshot dates and SHA-256, parameter summary, all validation numbers); `risk.model_runs`, `risk.land_grab_cells` and `risk.land_grab_parents` in PostGIS; tiles at Martin's `/land_grab_tiles/{z}/{x}/{y}`; `data/tiles/land_grab.json` for the map legend. The run id is `<model version>+<priors hash>-<feature year>-<input hash>`.

## Results (run `land-grab-0.1.0+1fe9638ab95a-2025-bebcc980`)

### Deforestation backtest

Fitted on features at the end of 2019 and PRODES 2020 clearing, parameters frozen, then each year forecast from the data available at the end of the year before. 85,610 cells with forest left.

| Forecast year | Model AUC | Model precision (AP) | Distance to frontier AP | Flat logistic AP | Persistence AP |
|---|---|---|---|---|---|
| 2021 | 0.899 | 0.241 | 0.213 | 0.236 | 0.170 |
| 2022 | 0.905 | 0.229 | 0.199 | 0.219 | 0.168 |
| 2023 | 0.902 | 0.158 | 0.125 | 0.150 | 0.110 |

The model ranks about as well as the baselines (AUC within 0.01) and is somewhat more precise on the cells that are cleared (average precision +0.03 over distance to the frontier). Calibration is good in the middle deciles; the riskiest decile is over-forecast (predicted 31%, observed 23% in 2021), mostly because 2020 was a high-clearing year and clearing fell afterwards. A year effect is the obvious next step.

### Held-out known cases (never shown to the backtest fit)

| Label | Cases | This model (grab) | Causes only | Distance to frontier | Flat logistic |
|---|---|---|---|---|---|
| First IBAMA embargo after 2020 | 3,323 of 93,621 cells | 0.843 | 0.835 | 0.849 | **0.858** |
| CAR cancelled vs active (cells) | 18,952 of 32,576 | **0.691** | 0.619 | 0.590 | 0.572 |

New embargoes follow fresh clearing, which the clearing-focused baselines capture slightly better. Cancelled CAR claims are where the grab posterior adds most: it is the only score that separates them from active claims reasonably.

### Fairness (2021 backtest, flagged = top 10% of grab scores)

| CAR claim size | Cells | Flagged | False alarms (flagged, not cleared) | Observed clearing |
|---|---|---|---|---|
| Small (family farm, ≤4 fiscal modules) | 6,843 | 16.7% | 23.2% | 13.3% |
| Medium | 7,386 | 18.0% | 24.1% | 10.5% |
| Large (>15 fiscal modules) | 24,357 | 28.6% | 34.5% | 7.6% |
| No CAR claim | 61,548 | 0.9% | 0.7% | 2.1% |

Small farms are flagged less often than large ones although their land is cleared more often, so the model does not penalise family farms for their size. Adding "land already cleared by 2008" as evidence that points away from a grab mattered: without it, a first short run (3,000 cells, 100 draws) flagged 32% of small-farm cells and 20% of large ones. Remoteness: remote cells (top third by distance to town) are flagged least (4.9%) and have the narrowest intervals, which partly reflects little activity there and partly the detection model; with only distance to town driving detection, "coverage" and "remoteness" are the same split for now.

### Diagnostics

Current fit: 4 chains × 500 draws on 20,000 cells, max R-hat 1.008. Backtest fit: max R-hat 1.020 (one evidence rate). Intervals are narrow for most cells, likely too narrow, because cells are treated as independent given their neighbourhood.

## Known limits

- **Not a legal finding.** A probability is a risk indicator. Legal review before any customer sees it; never name people from inferred data.
- **Missing inputs**: undesignated public forest (SFB CNFP) and SIGEF titles block non-Brazilian IPs; roads are IBGE BC250 2017 (OpenStreetMap was unreachable); no graph evidence yet (shared hashed owner, batch registrations), so TypeDB is not used in this prototype.
- **CAR history**: SICAR publishes current status only, and registration dates start in 2015 (system migration), so CAR status is evidence only in the current run and the backtest sees today's set of claims.
- **Detection**: one covariate (distance to town). DETER alerts, cloud cover and "flagged by us" (to avoid feedback loops) belong here.
- **Validation still to do**: spatial block cross-validation, posterior predictive checks on embargo counts, sensitivity to priors, value of information per cell.
- **Tiles**: res-8 tiles carry every evidence column as JSON and are heavy (~0.5 MB at zoom 11); fine locally, worth slimming before hosting.
