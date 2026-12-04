# Martin with its config baked in, for platforms without bind mounts (Fly.io).
# Local compose mounts config.yaml instead.
FROM ghcr.io/maplibre/martin:2.0.0
COPY fly-config.yaml /config/martin.yaml
CMD ["--config", "/config/martin.yaml"]
