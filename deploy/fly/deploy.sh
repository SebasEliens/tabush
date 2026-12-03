#!/usr/bin/env bash
# Create (first run) and deploy the tabush stack on Fly.io in São Paulo (gru).
# Safe to run again: it only creates what is missing, then redeploys.
#
#   FLY_API_TOKEN=... deploy/fly/deploy.sh            # everything
#   FLY_API_TOKEN=... deploy/fly/deploy.sh web        # one app: db, martin, api, web
#
# Env: FLY_ORG (default "personal"), TABUSH_FLY_PREFIX (default "tabush"; app and bucket
# names are global on Fly, so change it if a name is taken).
# Sign-in and the assistant (optional; without SUPABASE_URL the app has no sign-in and
# the assistant stays off): SUPABASE_URL, SUPABASE_ANON_KEY, ANTHROPIC_API_KEY.
set -euo pipefail
cd "$(dirname "$0")/../.."

ORG="${FLY_ORG:-personal}"
P="${TABUSH_FLY_PREFIX:-tabush}"
REGION=gru
BUCKET="$P-public"
APPS=("${@:-db martin api web}")
read -r -a APPS <<<"${APPS[*]}"

has_app() { flyctl apps list --json | jq -e --arg a "$1" 'any(.[]; .Name == $a)' >/dev/null; }
has_volume() { flyctl volumes list -a "$1" --json | jq -e --arg v "$2" 'any(.[]; .name == $v)' >/dev/null; }
has_secret() { flyctl secrets list -a "$1" --json | jq -e --arg s "$2" 'any(.[]; (.Name // .name) == $s)' >/dev/null; }

echo "== Apps"
for a in db martin api web pipeline; do
  has_app "$P-$a" || flyctl apps create "$P-$a" --org "$ORG"
done

echo "== Volumes (encrypted, daily snapshots)"
has_volume "$P-db" pgdata || flyctl volumes create pgdata -a "$P-db" -r "$REGION" -s 10 \
  --snapshot-retention 14 -y
has_volume "$P-pipeline" pipeline_data || flyctl volumes create pipeline_data \
  -a "$P-pipeline" -r "$REGION" -s 20 -y

echo "== Database credentials (generated once, only ever stored as Fly secrets)"
if ! has_secret "$P-db" POSTGRES_PASSWORD; then
  pw="$(openssl rand -hex 24)"
  flyctl secrets set --stage -a "$P-db" POSTGRES_PASSWORD="$pw" >/dev/null
  flyctl secrets set --stage -a "$P-martin" \
    DATABASE_URL="postgres://tabush:$pw@$P-db.internal:5432/tabush" >/dev/null
  flyctl secrets set --stage -a "$P-pipeline" \
    POSTGIS_URL="postgresql+psycopg://tabush:$pw@$P-db.internal:5432/tabush" >/dev/null
fi

echo "== Public bucket for tiles and open data"
# Sets AWS_* and BUCKET_NAME secrets on the pipeline app, which publishes to it.
has_secret "$P-pipeline" BUCKET_NAME || flyctl storage create -n "$BUCKET" -a "$P-pipeline" \
  --org "$ORG" --public -y

echo "== Sign-in and assistant secrets (from the environment, when given)"
signin=""
if [ -n "${SUPABASE_URL:-}" ] && [ -n "${SUPABASE_ANON_KEY:-}" ]; then
  signin=1
  api_secrets=(SUPABASE_URL="$SUPABASE_URL" SUPABASE_ANON_KEY="$SUPABASE_ANON_KEY")
  [ -n "${ANTHROPIC_API_KEY:-}" ] && api_secrets+=(ANTHROPIC_API_KEY="$ANTHROPIC_API_KEY")
  flyctl secrets set --stage -a "$P-api" "${api_secrets[@]}" >/dev/null
fi
web_auth=()
llm=()
if [ -n "$signin" ]; then
  # The anon key is public by design (row-level security protects the data).
  web_auth=(--env TABUSH_SUPABASE_URL="$SUPABASE_URL" --env TABUSH_SUPABASE_ANON_KEY="$SUPABASE_ANON_KEY")
  if [ -n "${ANTHROPIC_API_KEY:-}" ] || has_secret "$P-api" ANTHROPIC_API_KEY; then
    llm=(--env TABUSH_LLM_URL=/llm --env TABUSH_LLM_UPSTREAM="http://$P-api.internal:8000")
  fi
fi

deploy() { (cd "$1" && shift && flyctl deploy --remote-only --ha=false --yes "$@"); }
for a in "${APPS[@]}"; do
  echo "== Deploy $a"
  case "$a" in
    db) deploy docker/db -a "$P-db" ;;
    martin) deploy docker/martin -a "$P-martin" ;;
    api)
      if [ -z "$signin" ]; then echo "Skipped: SUPABASE_URL and SUPABASE_ANON_KEY not set"; continue; fi
      deploy . -a "$P-api" --config docker/api/fly.toml --dockerfile docker/api/Dockerfile ;;
    web) deploy web -a "$P-web" \
      --env TABUSH_MARTIN_UPSTREAM="http://$P-martin.internal:3000" \
      --env TABUSH_DATA_UPSTREAM="https://$BUCKET.fly.storage.tigris.dev" \
      "${web_auth[@]}" "${llm[@]}" ;;
    *) echo "Unknown app: $a (db, martin, api, web)" >&2; exit 2 ;;
  esac
done

echo "== Live at https://$P-web.fly.dev"
