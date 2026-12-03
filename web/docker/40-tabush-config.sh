#!/bin/sh
# Writes runtime config from env vars so the same image runs in every
# environment and on any cloud (12-factor). Empty TABUSH_API_URL = mock API.
set -eu
cat > /usr/share/nginx/html/config.js <<JS
window.__TABUSH_CONFIG__ = {
  apiUrl: "${TABUSH_API_URL:-}",
  mapStyleUrl: "${TABUSH_MAP_STYLE_URL:-}",
  tilesUrl: "${TABUSH_TILES_URL:-/tiles}",
  openDataUrl: "${TABUSH_OPEN_DATA_URL:-/open}",
  llmUrl: "${TABUSH_LLM_URL:-}",
  martinUrl: "${TABUSH_MARTIN_URL:-}",
};
JS
