export interface RuntimeConfig {
  apiUrl: string;
  mapStyleUrl: string;
  /** Base URL of static public-data tiles (PMTiles + provenance JSON). */
  tilesUrl: string;
  /** Base URL of the open data files (GeoParquet 2.0, graph tables, semantic model). */
  openDataUrl: string;
  /** Anthropic-compatible endpoint for the talk-to-the-data assistant; empty = off. The
   *  endpoint adds the API key, so the key never reaches the browser. */
  llmUrl: string;
  /** Martin tile server for model layers read from PostGIS (e.g. the land grab model);
   *  empty = model layers off. */
  martinUrl: string;
  /** Supabase project URL for sign-in (São Paulo region); empty = no sign-in (local dev,
   *  the docs site's mock). */
  supabaseUrl: string;
  /** Supabase anon (publishable) key. Public by design: row-level security protects data. */
  supabaseAnonKey: string;
}

declare global {
  interface Window {
    __TABUSH_CONFIG__?: Partial<RuntimeConfig>;
  }
}

export const config: RuntimeConfig = {
  apiUrl: "",
  mapStyleUrl: "",
  tilesUrl: "/tiles",
  openDataUrl: "/open",
  llmUrl: "/llm",
  martinUrl: "/martin",
  supabaseUrl: "",
  supabaseAnonKey: "",
  ...window.__TABUSH_CONFIG__,
};
