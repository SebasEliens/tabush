import { MapPin, Trees, X } from "lucide-react";
import { pct, type CellCols, type CellProps, type LandGrabMeta, type Measure } from "../api/landGrab";
import { riskRamp } from "../design/tokens";
import { carStatusText, dateLong } from "../format";
import { Badge, Button, Callout, Disclosure, MapPanel, SegmentedControl, Skeleton, Switch, riskLevel } from "../ui";
import { landGrabStops } from "./MapView";

// Causes, with the cell's own value, so a contribution reads in plain words.
const DRIVERS: { key: string; label: (c: CellCols) => string }[] = [
  { key: "old_frontier", label: (c) => `Clearing 3–5 years ago, ${km(c.old_frontier_km)} away` },
  { key: "road", label: (c) => `Nearest road ${km(c.road_km)} away` },
  { key: "forest", label: (c) => `Forest left: ${pct(Number(c.forest_frac ?? 0))}` },
  { key: "indigenous", label: (c) => (Number(c.indigenous_frac ?? 0) > 0.05 ? `Indigenous land on ${pct(Number(c.indigenous_frac))}` : "Outside indigenous land") },
  { key: "public_pa", label: (c) => (Number(c.public_pa_frac ?? 0) > 0.05 ? `Public protected area on ${pct(Number(c.public_pa_frac))}` : "Outside public protected areas") },
];
const km = (v: unknown) => (v === undefined || v === null ? "?" : `${Number(v) < 10 ? Number(v).toFixed(1) : Math.round(Number(v))} km`);

/* Legend and controls --------------------------------------------------------- */
export function LandGrabLegend({ meta, visible, onVisible, measure, onMeasure, open, onOpenChange, onFocus }: {
  meta: LandGrabMeta | null | undefined;
  visible: boolean;
  onVisible: (v: boolean) => void;
  measure: Measure;
  onMeasure: (m: Measure) => void;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onFocus: (bbox: [number, number, number, number]) => void;
}) {
  if (meta === null) return null; // model not run, or no tile server configured
  return (
    <MapPanel className="legend" label="Land grab model" open={open} onOpenChange={onOpenChange}
      title={<>Land grab model <Badge tone="accent">Research preview</Badge></>}>
      {!meta ? <Skeleton width="80%" height={10} /> : <LegendBody {...{ meta, visible, onVisible, measure, onMeasure, onFocus }} />}
    </MapPanel>
  );
}

function LegendBody({ meta, visible, onVisible, measure, onMeasure, onFocus }: {
  meta: LandGrabMeta; visible: boolean; onVisible: (v: boolean) => void; measure: Measure; onMeasure: (m: Measure) => void; onFocus: (bbox: [number, number, number, number]) => void;
}) {
  const stops = landGrabStops(measure);
  const bt = meta.backtest;
  const years = Object.keys(bt).sort();
  const avg = (model: string, k: "auc" | "avg_precision") => years.reduce((s, y) => s + bt[y][model][k], 0) / years.length;
  return (
    <>
      <Switch checked={visible} onChange={onVisible} label="Show model on the map"
        hint={`${meta.cells.toLocaleString("en-GB")} H3 cells (74 ha) · evidence to ${meta.feature_year}`} />
      <SegmentedControl label="Colour cells by" value={measure} onChange={onMeasure}
        options={[{ value: "grab", label: "Land grab now" }, { value: "clear", label: `Clearing ${meta.forecast_year}` }]} />
      <div className="legend__ramp">{riskRamp.map((c) => <span key={c} style={{ background: c }} />)}</div>
      <div className="row-between num"><span>{pct(stops[0])}</span><span>{pct(stops[2])}</span><span>{pct(stops[4])}+</span></div>
      <span>
        {measure === "grab"
          ? "Chance the land is being illegally appropriated, given the evidence and what could not be observed."
          : `Chance of new clear-cutting in the PRODES year ${meta.forecast_year} (Aug–Jul).`}{" "}
        Click a cell for the evidence.
      </span>
      <Button size="sm" variant="ghost" icon={MapPin} onClick={() => onFocus(meta.bbox)}>Show the whole municipality</Button>
      <Disclosure title="How well does it work?">
        <div className="stack-2">
          <span>
            Backtest: fitted on 2020, forecasting clearing in {years.join(", ")} with frozen parameters.
            Ranking (AUC) {avg("bayesian", "auc").toFixed(2)} vs {avg("distance_to_frontier", "auc").toFixed(2)} for distance to recent clearing;
            precision on cleared cells {avg("bayesian", "avg_precision").toFixed(2)} vs {avg("distance_to_frontier", "avg_precision").toFixed(2)}.
          </span>
          {meta.held_out.first_embargo_after && (
            <span>
              First embargoes after 2020 (never seen by the fit): AUC {meta.held_out.first_embargo_after.auc.bayesian_grab.toFixed(2)},
              vs {meta.held_out.first_embargo_after.auc.distance_to_frontier.toFixed(2)} for distance to recent clearing.
            </span>
          )}
          {meta.fairness.size_class && <FairnessTable rows={meta.fairness.size_class} />}
        </div>
      </Disclosure>
      <Disclosure title="Data and model">
        <div className="stack-2">
          <span>Model {meta.model_version}</span>
          <span>Run {dateLong(meta.created_at.slice(0, 10))}</span>
          {Object.entries(meta.inputs).map(([k, v]) => (
            <span key={k} title={`sha256 ${v.sha256}`}>{k.replace(/_/g, " ")} · snapshot {dateLong(v.snapshot_date)}</span>
          ))}
        </div>
      </Disclosure>
    </>
  );
}

function FairnessTable({ rows }: { rows: Record<string, { flag_rate: number; false_alarm_rate?: number; cells: number }> }) {
  const order = ["small", "medium", "large", "no CAR claim"];
  return (
    <table className="lg-table" aria-label="Flag rates by property size, 2021 backtest">
      <thead><tr><th>CAR size (2021)</th><th>Flagged</th><th>False alarms</th></tr></thead>
      <tbody>
        {order.filter((k) => rows[k]).map((k) => (
          <tr key={k}><td>{k === "small" ? "Small (family farm)" : k[0].toUpperCase() + k.slice(1)}</td><td className="num">{pct(rows[k].flag_rate)}</td><td className="num">{rows[k].false_alarm_rate !== undefined ? pct(rows[k].false_alarm_rate) : "–"}</td></tr>
        ))}
      </tbody>
    </table>
  );
}

/* Evidence for one cell --------------------------------------------------------- */
export function CellEvidencePanel({ cell, meta, open, onOpenChange, onClose }: {
  cell: CellProps;
  meta: LandGrabMeta;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onClose: () => void;
}) {
  const parent = cell.res < 8;
  return (
    <div className="lg-evidence">
      <MapPanel label="Cell evidence" open={open} onOpenChange={onOpenChange}
        title={parent ? `Area of ${cell.cells} cells` : "Cell evidence"}>
        <div className="stack-3 lg-evidence__body">
          {parent ? <ParentBody cell={cell} meta={meta} /> : <CellBody cell={cell} meta={meta} />}
        </div>
      </MapPanel>
      <Button size="sm" variant="ghost" iconOnly icon={X} aria-label="Close cell evidence" className="lg-evidence__close" onClick={onClose} />
    </div>
  );
}

function ParentBody({ cell, meta }: { cell: CellProps; meta: LandGrabMeta }) {
  return (
    <>
      <Verdict label="Land grab, average" value={cell.p_grab} />
      <span className="text-sm">Highest cell {pct(cell.p_grab_max ?? 0)}. Clearing {meta.forecast_year}: average {pct(cell.p_clear)}, highest {pct(cell.p_clear_max ?? 0)}.</span>
      <span className="text-xs text-muted">Zoom in to see the evidence for each 74 ha cell.</span>
    </>
  );
}

function CellBody({ cell, meta }: { cell: CellProps; meta: LandGrabMeta }) {
  const c: CellCols = cell.cols ? JSON.parse(cell.cols) : {};
  const n = (k: string) => Number(c[k] ?? 0);
  const contributions = [
    ...DRIVERS.map((d) => ({ label: d.label(c), value: n(`c_${d.key}`), kind: "cause" })),
    { label: "Neighbourhood (~250 km² around it)", value: n("block_effect"), kind: "cause" },
    ...meta.evidence.map((k) => ({ label: meta.labels[k] ?? k, value: n(`llr_${k}`), kind: "evidence" })),
  ].filter((x) => Math.abs(x.value) >= 0.05).sort((a, b) => Math.abs(b.value) - Math.abs(a.value));
  const max = Math.max(1, ...contributions.map((x) => Math.abs(x.value)));
  return (
    <>
      <div className="text-xs text-muted lg-evidence__id">H3 cell {cell.h3}<br />{c.main_car_id ? `CAR ${c.main_car_id}` : "No CAR claim"}</div>
      <Verdict label="Land grab" value={cell.p_grab} lo={cell.p_grab_lo} hi={cell.p_grab_hi} />
      <div className="text-sm">
        Before evidence (causes only): {pct(cell.p_prior ?? 0)}.
        {" "}Clearing in {meta.forecast_year}: <strong>{pct(cell.p_clear)}</strong> <span className="text-muted">({pct(cell.p_clear_lo ?? 0)}–{pct(cell.p_clear_hi ?? 0)})</span>.
      </div>

      <section aria-label="What moved the score" className="stack-2">
        <strong className="text-sm">What moved it</strong>
        <ul className="lg-bars">
          {contributions.slice(0, 7).map((x) => (
            <li key={x.label}>
              <span className="lg-bars__label">{x.label}{x.kind === "evidence" && <span className="text-muted"> · evidence</span>}</span>
              <span className="lg-bars__track" aria-hidden>
                <span className={`lg-bars__fill ${x.value > 0 ? "lg-bars__fill--up" : "lg-bars__fill--down"}`} style={{ width: `${(50 * Math.abs(x.value)) / max}%` }} />
              </span>
              <span className="num lg-bars__value">{x.value > 0 ? "+" : "−"}{Math.abs(x.value).toFixed(1)}</span>
            </li>
          ))}
        </ul>
        <span className="text-xs text-muted">Log-odds: + raises, − lowers the chance. Causes set the starting point; evidence updates it.</span>
      </section>

      <Disclosure title="Signals and coverage" meta={`${meta.evidence.filter((k) => c[`y_${k}`]).length} recorded`}>
        <ul className="lg-signals">
          {meta.evidence.map((k) => {
            const seen = !!c[`y_${k}`];
            const covered = !!c[`m_${k}`];
            const d = k === "embargo" ? Number(c.detect_embargo ?? 1) : undefined;
            return (
              <li key={k}>
                <span>{meta.labels[k] ?? k}</span>
                <span className={seen ? "lg-signal lg-signal--on" : covered ? "lg-signal" : "lg-signal lg-signal--na"}>
                  {seen ? "Recorded" : covered ? (d !== undefined ? `Not recorded · ${pct(d)} chance it would be` : "Not recorded") : "Not covered, no information"}
                </span>
              </li>
            );
          })}
        </ul>
      </Disclosure>

      <Disclosure title="Records and context">
        <ul className="lg-signals">
          <li><span>Forest left</span><span className="num">{pct(n("forest_frac"))}</span></li>
          <li><span>Cleared in the last 3 years</span><span className="num">{pct(n("recent_cleared_frac"))}</span></li>
          <li><span>Distance to recent clearing</span><span className="num">{n("frontier_km").toFixed(1)} km</span></li>
          <li><span>Distance to a town</span><span className="num">{n("town_km").toFixed(0)} km</span></li>
          {c.main_car_id && <li><span>Largest CAR claim</span><span>{String(c.main_car_size_class ?? "")} · {carStatusText[String(c.main_car_status)] ?? c.main_car_status}</span></li>}
          <li><span>IBAMA embargoes touching the cell</span><span className="num">{n("embargo_count")}</span></li>
        </ul>
      </Disclosure>
      <Callout tone="info" title="A risk indicator, not an accusation">
        Check the records before acting. Sources: {Object.keys(meta.inputs).length} public datasets, model {meta.model_version}.
      </Callout>
    </>
  );
}

function Verdict({ label, value, lo, hi }: { label: string; value: number; lo?: number; hi?: number }) {
  const lvl = riskLevel(value);
  return (
    <div className="lg-verdict">
      <Trees size={18} aria-hidden />
      <div>
        <div className="text-xs text-muted">{label}</div>
        <div><span className="lg-verdict__value">{pct(value)}</span> <span className="risk-chip"><i style={{ background: lvl.color }} />{lvl.label}</span></div>
        {lo !== undefined && hi !== undefined && <div className="text-xs text-muted">90% credible interval {pct(lo)}–{pct(hi)}</div>}
      </div>
    </div>
  );
}
