# PostGIS with the H3 extension (h3-pg), so cells can be indexed, joined and drawn in
# the database. A plain OCI image that runs on any container platform; in production
# use a managed Postgres in a Brazil region with both extensions enabled.
FROM postgis/postgis:17-3.5
# The image is Debian bullseye, whose PGDG packages moved to the archive mirror.
# An optional build secret "ca" adds a corporate/proxy CA certificate for apt.
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then \
      cp /run/secrets/ca /usr/local/share/ca-certificates/build-ca.crt && update-ca-certificates; \
    fi \
 && sed -i 's#http://apt.postgresql.org/pub/repos/apt/\? bullseye-pgdg#https://apt-archive.postgresql.org/pub/repos/apt bullseye-pgdg-archive#' \
      /etc/apt/sources.list.d/pgdg.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends postgresql-17-h3 \
 && rm -rf /var/lib/apt/lists/*
COPY initdb/ /docker-entrypoint-initdb.d/
