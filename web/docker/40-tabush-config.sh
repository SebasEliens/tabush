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
  supabaseUrl: "${TABUSH_SUPABASE_URL:-}",
  supabaseAnonKey: "${TABUSH_SUPABASE_ANON_KEY:-}",
};
JS

# nginx locations for /tiles, /open and /martin. Upstreams are resolved at request time
# (through a variable), so nginx starts even when Martin is stopped or not deployed yet.
conf=/etc/nginx/tabush.d/data.conf
resolver="${TABUSH_DNS_RESOLVER:-$(awk '/^nameserver/ { print $2; exit }' /etc/resolv.conf)}"
case "$resolver" in *:*) resolver="[$resolver]" ;; esac

if [ -n "${TABUSH_DATA_UPSTREAM:-}${TABUSH_MARTIN_UPSTREAM:-}${TABUSH_LLM_UPSTREAM:-}" ]; then
  echo "resolver $resolver valid=30s;" > "$conf"
else
  : > "$conf"
fi

if [ -n "${TABUSH_DATA_UPSTREAM:-}" ]; then
  # Public object storage bucket, e.g. https://tabush-public.fly.storage.tigris.dev.
  # Same origin for the browser, so no CORS setup; Range headers pass through.
  data_host="$(echo "$TABUSH_DATA_UPSTREAM" | sed -E 's#^https?://##; s#/.*$##')"
  for prefix in tiles open; do
    cat >> "$conf" <<NGINX
location /$prefix/ {
  set \$data_upstream "$TABUSH_DATA_UPSTREAM";
  proxy_pass \$data_upstream;
  proxy_set_header Host $data_host;
  proxy_ssl_server_name on;
  proxy_ssl_name $data_host;
  proxy_http_version 1.1;
  proxy_hide_header Set-Cookie;
  proxy_hide_header Access-Control-Allow-Origin;
  add_header Cache-Control "public, max-age=3600";
  add_header Access-Control-Allow-Origin "*";
}
NGINX
  done
else
  # Local files: mounted from data/tiles and data/open in compose.
  cat >> "$conf" <<'NGINX'
# PMTiles are read with HTTP range requests, which nginx serves natively.
location /tiles/ { add_header Cache-Control "public, max-age=3600"; }

# Open data files (GeoParquet 2.0 + graph tables), read by DuckDB-WASM with HTTP range
# requests. CORS so other browser tools (RustGIS, notebooks) can open them by URL.
location /open/ {
  add_header Cache-Control "public, max-age=3600";
  add_header Access-Control-Allow-Origin "*";
}
NGINX
fi

if [ -n "${TABUSH_MARTIN_UPSTREAM:-}" ]; then
  # Martin on the private network, e.g. http://tabush-martin.internal:3000. Not public.
  cat >> "$conf" <<NGINX
location /martin/ {
  set \$martin_upstream "$TABUSH_MARTIN_UPSTREAM";
  rewrite ^/martin/(.*)\$ /\$1 break;
  proxy_pass \$martin_upstream;
  proxy_http_version 1.1;
  add_header Cache-Control "public, max-age=300";
}
NGINX
fi

if [ -n "${TABUSH_LLM_UPSTREAM:-}" ]; then
  # The Claude gateway (tabush.api.llm) on the private network, e.g.
  # http://tabush-api.internal:8000. It checks the user's sign-in and adds the API key.
  cat >> "$conf" <<NGINX
location /llm/ {
  set \$llm_upstream "$TABUSH_LLM_UPSTREAM";
  rewrite ^/llm/(.*)\$ /\$1 break;
  proxy_pass \$llm_upstream;
  proxy_http_version 1.1;
  proxy_read_timeout 600s;
  client_max_body_size 20m;
  add_header Cache-Control "no-store";
}
NGINX
fi
