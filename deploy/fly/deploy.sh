#!/usr/bin/env bash
# Create (first run) and deploy the tabush stack on Fly.io in São Paulo (gru).
# Safe to run again: it only creates what is missing, then redeploys.
#
#   FLY_API_TOKEN=... deploy/fly/deploy.sh            # everything
#   FLY_API_TOKEN=... deploy/fly/deploy.sh web        # one app: db, martin, web
#
# Env: FLY_ORG (default "personal"), TABUSH_FLY_PREFIX (default "tabush"; app and bucket
# names are global on Fly, so change it if a name is taken).
set -euo pipefail
cd "$(dirname "$0")/../.."

ORG="${FLY_ORG:-personal}"
P="${TABUSH_FLY_PREFIX:-tabush}"
REGION=gru
BUCKET="$P-public"
APPS=("${@:-db martin web}")
read -r -a APPS <<<"${APPS[*]}"

has_app() { flyctl apps list --json | jq -e --arg a "$1" 'any(.[]; .Name == $a)' >/dev/null; }
has_volume() { flyctl volumes list -a "$1" --json | jq -e --arg v "$2" 'any(.[]; .name == $v)' >/dev/null; }
has_secret() { flyctl secrets list -a "$1" --json | jq -e --arg s "$2" 'any(.[]; (.Name // .name) == $s)' >/dev/null; }

echo "== Apps"
for a in db martin web pipeline; do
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

deploy() { (cd "$1" && shift && flyctl deploy --remote-only --ha=false --yes "$@"); }
for a in "${APPS[@]}"; do
  echo "== Deploy $a"
  case "$a" in
    db) deploy docker/db -a "$P-db" ;;
    martin) deploy docker/martin -a "$P-martin" ;;
    web) deploy web -a "$P-web" \
      --env TABUSH_MARTIN_UPSTREAM="http://$P-martin.internal:3000" \
      --env TABUSH_DATA_UPSTREAM="https://$BUCKET.fly.storage.tigris.dev" ;;
    *) echo "Unknown app: $a (db, martin, web)" >&2; exit 2 ;;
  esac
done

echo "== Live at https://$P-web.fly.dev"
