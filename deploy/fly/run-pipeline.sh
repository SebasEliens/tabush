#!/usr/bin/env bash
# Run one ingest or model step on a one-off Fly Machine in São Paulo and wait for it.
#
#   FLY_API_TOKEN=... deploy/fly/run-pipeline.sh python -m tabush.ingest.car --municipio 1507300
#   FLY_API_TOKEN=... deploy/fly/run-pipeline.sh python -m tabush.risk.land_grab --municipio 1507300
#
# Builds docker/pipeline (needs Docker), pushes it to the Fly registry, runs the command
# with the pipeline_data volume at /data, prints the logs and exits with the step's code.
# Outputs in data/tiles and data/open are then published to the public bucket.
set -euo pipefail
cd "$(dirname "$0")/../.."
[ $# -gt 0 ] || { echo "usage: $0 <command...>" >&2; exit 2; }

P="${TABUSH_FLY_PREFIX:-tabush}"
APP="$P-pipeline"
IMAGE="registry.fly.io/$APP:$(git rev-parse --short HEAD)"
NAME="run-$(date +%Y%m%d-%H%M%S)"
API="https://api.machines.dev/v1/apps/$APP/machines"
auth=(-H "Authorization: Bearer $FLY_API_TOKEN")

flyctl auth docker
docker build -f docker/pipeline/Dockerfile -t "$IMAGE" .
docker push "$IMAGE"

flyctl machine run "$IMAGE" "$@" -a "$APP" -r gru --name "$NAME" \
  -v pipeline_data:/data --restart no --vm-size performance-2x --vm-memory 8192 --detach
id="$(curl -fsS "${auth[@]}" "$API" | jq -r --arg n "$NAME" '.[] | select(.name == $n) | .id')"
echo "Machine $id running: $*"

# Wait for the step to finish; long runs are fine, each wait call is capped at 60 s.
for _ in $(seq 1 480); do  # up to 8 hours
  curl -fsS "${auth[@]}" "$API/$id/wait?state=stopped&timeout=60" >/dev/null 2>&1 && break
  sleep 1
done

flyctl logs -a "$APP" --machine "$id" --no-tail || true
code="$(curl -fsS "${auth[@]}" "$API/$id" \
  | jq -r '[.events[] | select(.type == "exit")][0].request.exit_event.exit_code // 1')"
curl -fsS -X DELETE "${auth[@]}" "$API/$id?force=true" >/dev/null || true
echo "Step exited with code $code"
exit "$code"
