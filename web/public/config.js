// Default runtime config for local dev. In containers this file is generated
// from environment variables by docker-entrypoint.d/40-tabush-config.sh.
window.__TABUSH_CONFIG__ = {
  apiUrl: "",          // empty = use the in-browser mock API
  mapStyleUrl: "",     // empty = built-in OpenStreetMap raster style
  tilesUrl: "/tiles",  // public data layers (PMTiles); see data/tiles
  openDataUrl: "/open", // open data files for talk-to-the-data; see data/open
  llmUrl: "/llm",      // Claude API proxy that adds ANTHROPIC_API_KEY (vite dev/preview)
  martinUrl: "/martin", // Martin tiles from PostGIS (vite proxies to TABUSH_MARTIN_TARGET)
  supabaseUrl: "",     // empty = no sign-in; set with supabaseAnonKey to test sign-in locally
  supabaseAnonKey: "",
};
