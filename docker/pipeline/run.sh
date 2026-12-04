#!/bin/sh
# Run one pipeline step, then publish the public outputs.
#
#   tabush-run python -m tabush.ingest.car --municipio 1507300
#
# /data is a Fly volume in São Paulo that keeps raw and derived data between runs.
# Afterwards data/tiles and data/open (public, open-licence layers only) are synced to
# the public bucket that the web app serves. Raw and derived data never leave the volume.
set -eu
"$@"
if [ -n "${BUCKET_NAME:-}" ]; then
  for prefix in tiles open; do
    if [ -d "$TABUSH_DATA_DIR/$prefix" ]; then
      aws s3 sync "$TABUSH_DATA_DIR/$prefix" "s3://$BUCKET_NAME/$prefix" \
        --endpoint-url "${AWS_ENDPOINT_URL_S3:-https://fly.storage.tigris.dev}" --only-show-errors
      echo "Published $prefix/ to s3://$BUCKET_NAME/$prefix"
    fi
  done
fi
