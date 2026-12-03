# Demo: restorecheck with Docker Compose

A complete, local setup in one command:

- **postgres**: a `shop` database with sample customers, orders and order lines;
- **backup**: a job that writes a `pg_dump -Fc` of it every minute into a shared volume;
- **restorecheck**: `restorecheck serve`, verifying the newest dump every minute in a throwaway
  PostgreSQL container;
- **prometheus**, **alertmanager** and **grafana** with the [monitoring bundle](../../monitoring).

## Start

You need Docker with Compose v2. From this directory:

```sh
docker compose up -d --build
```

On Linux, restorecheck needs the group of the Docker socket to start its throwaway containers:

```sh
DOCKER_GID=$(stat -c %g /var/run/docker.sock) docker compose up -d --build
```

(Docker Desktop on macOS and Windows needs no `DOCKER_GID`.) The first verification starts within a minute
of the first backup.

## What to look at

| Where | What |
|---|---|
| <http://127.0.0.1:3000> | Grafana with the restorecheck dashboard (anonymous viewer) |
| <http://127.0.0.1:9187/metrics> | the metrics of `restorecheck serve` |
| <http://127.0.0.1:9090/alerts> | the alert rules in Prometheus |
| <http://127.0.0.1:9093> | Alertmanager |
| `docker compose logs -f restorecheck` | one JSON line per step: backup found, restore, checks |

The configuration is [`restorecheck.yaml`](restorecheck.yaml): it checks the table count, minimum row
counts, the age of the newest order and that no order line points to a missing order.

## Break a backup

```sh
./break-backup.sh
```

The script stops the backup job and stores a truncated copy of the newest dump as the newest backup, as a
backup job killed halfway through would. Within a minute or two:

- `restorecheck_last_run_status{status="failed"}` becomes 1 and the dashboard turns red;
- the `RestoreCheckFailed` alert fires in Prometheus and reaches Alertmanager;
- after ten minutes without a new backup, the `max_backup_age` check fails as well.

A one-shot verification shows the exit code a cron job or CI would see:

```sh
docker compose run --rm --no-deps restorecheck run --target shop; echo "exit code: $?"   # 1
```

Resume good backups with `docker compose start backup`; the next verification passes again.

## Clean up

```sh
docker compose down -v
```

[`e2e.sh`](e2e.sh) runs the whole story as a test (CI runs it on every change): start, a good backup
passes, a truncated one fails with exit code 1, the metric and the alert show it.

The demo uses fixed passwords and an API token for convenience and binds every port to 127.0.0.1. Set
`POSTGRES_PASSWORD`, `GRAFANA_ADMIN_PASSWORD` and `RESTORECHECK_API_TOKEN` before exposing it anywhere.
