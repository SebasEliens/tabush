# Deploying to Fly.io (São Paulo)

The pilot runs on [Fly.io](https://fly.io) in **gru (São Paulo)**: data stays in Brazil
(LGPD), and the pipeline runs from a Brazilian IP, which CNFP and SIGEF require. Each
Compose service is its own Fly app on Fly's private network. Nothing here is
Fly-specific beyond the `fly.toml` files and these scripts: the images are the same
plain OCI images that `compose.yaml` runs.

```
            internet
               │ https
        ┌──────▼──────┐   /tiles, /open   ┌─────────────────────────┐
        │ tabush-web  ├──────────────────►│ Tigris bucket           │
        │ nginx :8080 │                   │ tabush-public (public)  │
        └──────┬──────┘                   └────────────▲────────────┘
     /martin   │ private network (.internal)           │ publish tiles/, open/
        ┌──────▼────────┐  SQL  ┌─────────────────┐    │
        │ tabush-martin ├──────►│ tabush-db       │◄───┤ POSTGIS_URL
        │ :3000         │       │ PostGIS + h3-pg │    │
        └───────────────┘       │ volume pgdata   │  ┌─┴──────────────────────┐
                                └─────────────────┘  │ tabush-pipeline        │
                                                     │ one-off Machine per    │
                                                     │ step, volume /data     │
                                                     └────────────────────────┘
```

| App | Source | Public? | Notes |
|---|---|---|---|
| `tabush-web` | `web/fly.toml` | yes, `https://tabush-web.fly.dev` | Stops when idle, starts on the next request. Proxies `/tiles` and `/open` to the bucket and `/martin` to Martin, so the browser sees one origin. |
| `tabush-martin` | `docker/martin/fly.toml` | no | Publishes the `risk` schema as vector tiles. |
| `tabush-db` | `docker/db/fly.toml` | no | Our own PostGIS + h3-pg image on a 10 GB encrypted volume with daily snapshots (14 days). |
| `tabush-pipeline` | `docker/pipeline/Dockerfile` | no | No long-running Machine. Each ingest or model step is a one-off Machine with the `pipeline_data` volume (20 GB) at `/data`. |

Raw and derived data stay on the pipeline volume in São Paulo. Only `data/tiles/` and
`data/open/` (open-licence layers, CPF/CNPJ already hashed) go to the public bucket.

## First deploy

1. Create a Fly account and add a card. A pilot costs roughly US$10–20 a month
   (db and Martin always on, web scales to zero, pipeline billed per run).
2. Create a deploy token, `fly tokens create org -n tabush-ci`, and save it as the
   repository secret **`FLY_API_TOKEN`** (Settings → Secrets and variables → Actions).
   Optional repository variables: `FLY_ORG` (default `personal`) and
   `TABUSH_FLY_PREFIX` (default `tabush`; app and bucket names are global on Fly, so
   change it if one is taken).
3. Run **Actions → Deploy to Fly.io → Run workflow**. On the first run
   `deploy/fly/deploy.sh` creates the four apps, both volumes, the database password
   (generated, only ever stored as Fly secrets), and the public bucket, then deploys
   db, Martin and web. Later runs only redeploy.
4. Pin the bucket to Brazil: `fly storage dashboard tabush-public` → Settings →
   Location → single region, São Paulo (gru). It holds only public open data, but
   this keeps every byte in Brazil.

The same script runs from a laptop with [flyctl](https://fly.io/docs/flyctl/install/)
installed: `FLY_API_TOKEN=$(fly auth token) deploy/fly/deploy.sh [db] [martin] [web]`.

## Loading data

Run pipeline steps with **Actions → Pipeline step on Fly.io**, one at a time, in the
order of [docs/land-grab-model.md](../../docs/land-grab-model.md):

```
python -m tabush.ingest.indigenous_lands
python -m tabush.ingest.protected_areas
python -m tabush.ingest.car --municipio 1507300
python -m tabush.ingest.municipalities --municipio 1507300
python -m tabush.ingest.prodes --municipio 1507300
python -m tabush.ingest.embargoes --municipio 1507300
python -m tabush.ingest.bc250 --municipio 1507300
python -m tabush.risk.land_grab
```

Each step builds `docker/pipeline` from the commit, runs it on a performance Machine
(2 CPU, 8 GB) in gru, prints the logs, fails the workflow if the step fails, and
publishes `tiles/` and `open/` to the bucket. The model step also writes its run into
PostGIS, which Martin serves straight away. Locally:
`FLY_API_TOKEN=... deploy/fly/run-pipeline.sh python -m tabush.ingest.car --municipio 1507300`
(needs Docker).

To reuse what you already built on a laptop instead, copy it up:

```sh
fly proxy 15432:5432 -a tabush-db &       # then pg_dump your local risk schema into it
pg_dump -n risk postgres://tabush:tabush@localhost:5432/tabush \
  | psql "postgres://tabush:$PASSWORD@localhost:15432/tabush"
```

## Operating it

| Task | Command |
|---|---|
| Logs | `fly logs -a tabush-web` (or `-martin`, `-db`) |
| psql | `fly proxy 15432:5432 -a tabush-db`, then connect to `localhost:15432` |
| Database password | stored only as the `POSTGRES_PASSWORD` secret; to rotate, `ALTER USER` and then set it again on db, Martin (`DATABASE_URL`) and pipeline (`POSTGIS_URL`) |
| Restore a snapshot | `fly volumes snapshots list <vol-id>`, then `fly volumes create pgdata --snapshot-id <id> -r gru` |
| Redeploy one app | Actions → Deploy to Fly.io with `apps` = `web` |

## Not yet

- **TypeDB**: one more app with a volume when the graph is in use.
- **The assistant on `/ask`**: `TABUSH_LLM_URL` stays empty, so only worked examples
  run. A public proxy holding our Claude API key needs auth and rate limits first.
- **Managed database**: running Postgres ourselves (backups, upgrades) is fine for a
  pilot. For paying lenders, move it to a managed Postgres in São Paulo with PostGIS
  and h3-pg (for example AWS RDS in sa-east-1); only `DATABASE_URL` and `POSTGIS_URL`
  change.
- **Auth**: the app is public, with mock tenants. Put it behind sign-in before any
  partner data goes in.
