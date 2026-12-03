# restorecheck

`restorecheck` proves that database backups can actually be restored. On a schedule it takes the
latest PostgreSQL backup made by any tool (a `pg_dump` cron job, a script, a backup operator), restores it
into a throwaway PostgreSQL instance, runs checks against the restored data, removes the instance and
reports the result as an exit code, a JSON report, Prometheus metrics and notifications. It does not make
backups; it verifies the ones you already have.

> **Work in progress.** `restorecheck run` and the daemon `restorecheck serve` work, with reports, metrics and
> notifications; the container image, Kubernetes support and releases are being built. The requirements are in
> [docs/SPEC.md](docs/SPEC.md) and the roadmap is in [docs/PLAN.md](docs/PLAN.md).

## Quick start

You need Docker and [uv](https://docs.astral.sh/uv/), on a Linux host. (On Windows or macOS, Docker Desktop
does not route container addresses to the host; run restorecheck inside a container there, see
[SPEC §6](docs/SPEC.md#6-restore-engines).)

```sh
git clone https://github.com/r671h/restorecheck && cd restorecheck
uv sync

# A backup to verify: any pg_dump output (custom, plain or gzip-compressed plain).
mkdir -p backups
pg_dump -Fc -d shop -f backups/shop-$(date +%F).dump

cat > restorecheck.yaml <<'EOF'
version: 1
targets:
  - name: shop
    source: {type: local, path: ./backups, pattern: "shop-*.dump"}
    restore: {postgres_image: "postgres:17-alpine"}
    assertions:
      max_backup_age: 26h
      min_tables: 5
      tables:
        orders: {min_rows: 1000}
      sql:
        - name: no orphan order lines
          query: >-
            select count(*) = 0 from order_lines l
            left join orders o on o.id = l.order_id where o.id is null
EOF

uv run restorecheck validate-config
uv run restorecheck run          # a table per target; --output json for machines
echo "exit code: $?"             # 0 passed, 1 backup is bad, 2 config error, 3 could not verify
```

restorecheck finds the newest matching backup, restores it into a container that only it can reach (no
published ports, removed afterwards), runs the checks and exits with the result, ready for cron, CI or a
Kubernetes CronJob. [`examples/restorecheck.yaml`](examples/restorecheck.yaml) shows every setting.

To keep it running instead, give targets a cron `schedule` and start `restorecheck serve`: it verifies each
target on its schedule (in `TZ`, default UTC) and serves Prometheus metrics, `/healthz` and `/readyz` on
`metrics.listen` (default `0.0.0.0:9187`). `SIGHUP` reloads the configuration; `SIGTERM` lets running restores
finish first. Details: [SPEC §9](docs/SPEC.md#9-daemon-mode-serve).

## License

Copyright 2026 Ruslan Hryshchenko. Licensed under the [Apache License 2.0](LICENSE).
