import { useEffect, useState } from "react";
import { config } from "../config";
import { tilesUrl } from "./publicLayers";

// The land grab and deforestation model (src/tabush/risk/land_grab). Cell results
// live in PostGIS and are drawn by Martin as vector tiles; a small provenance file
// next to the public tiles (land_grab.json) names the run, its inputs and its
// validation results for the legend.

export type Measure = "grab" | "clear";

export interface Metrics { n: number; positives: number; auc: number; avg_precision: number; brier: number; top_decile_capture: number }

export interface FairnessRow {
  cells: number;
  mean_p_grab: number;
  flag_rate: number;
  mean_interval_width: number;
  false_alarm_rate?: number;
  observed_clearing?: number;
  mean_p_clear?: number;
}

export interface LandGrabMeta {
  layer: "land_grab";
  run_id: string;
  model_version: string;
  feature_year: number;
  forecast_year: number;
  created_at: string;
  inputs: Record<string, { snapshot_date: string; sha256: string }>;
  labels: Record<string, string>;
  evidence: string[];
  drivers: string[];
  cells: number;
  high_grab_cells: number;
  bbox: [number, number, number, number];
  backtest: Record<string, Record<string, Metrics>>;
  held_out: Record<string, { positives: number; n: number; auc: Record<string, number> }>;
  fairness: { flag_threshold: number; size_class?: Record<string, FairnessRow>; remoteness?: Record<string, FairnessRow> };
}

/** Properties of one cell in the Martin tiles. Res 8 cells carry the evidence in `cols`. */
export interface CellProps {
  h3: string;
  res: number;
  p_grab: number;
  p_clear: number;
  // res 8
  p_prior?: number;
  p_grab_lo?: number;
  p_grab_hi?: number;
  p_clear_lo?: number;
  p_clear_hi?: number;
  cols?: string;
  // parents (res 6 and 7)
  cells?: number;
  p_grab_max?: number;
  p_clear_max?: number;
}

/** The flat columns stored per cell (risk.land_grab_cells.cols). */
export type CellCols = Record<string, number | string | boolean | null>;

export const martinTilesUrl = () =>
  config.martinUrl ? new URL(`${config.martinUrl.replace(/\/$/, "")}/land_grab_tiles/{z}/{x}/{y}`, window.location.href).toString().replace(/%7B/g, "{").replace(/%7D/g, "}") : "";

let request: Promise<LandGrabMeta | null> | undefined;

/** Provenance of the latest model run; null when the model hasn't been run or Martin is off. */
export function useLandGrabMeta(): LandGrabMeta | null | undefined {
  const [meta, setMeta] = useState<LandGrabMeta | null>();
  useEffect(() => {
    let live = true;
    request ??= (async () => {
      if (!config.martinUrl) return null;
      try {
        const res = await fetch(tilesUrl("land_grab.json"));
        if (!res.ok || !res.headers.get("content-type")?.includes("json")) return null;
        return (await res.json()) as LandGrabMeta;
      } catch {
        return null;
      }
    })();
    request.then((m) => live && setMeta(m));
    return () => {
      live = false;
    };
  }, []);
  return meta;
}

export const pct = (v: number) => `${Math.round(v * 100)}%`;
