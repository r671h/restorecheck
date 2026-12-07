# Quick start

Verify a local `pg_dump` in about five minutes. You need Docker and a dump; restorecheck runs in a container
next to the throwaway database it starts, so this works on Linux, macOS and Windows alike.

## 1. A backup

Any `pg_dump` output works: custom format (`-Fc`), plain SQL, or gzip-compressed plain SQL.

```sh
mkdir -p backups
pg_dump -Fc -d shop -f backups/shop-$(date +%F).dump
```

## 2. A configuration

`restorecheck.yaml` in the same directory:

```yaml
version: 1
targets:
  - name: shop
    source:
      type: local
      path: /backups              # the path inside the container
      pattern: "shop-*.dump"
    restore:
      postgres_image: postgres:17-alpine   # at least the version of your pg_dump
    assertions:
      max_backup_age: 26h
      min_tables: 5
      tables:
        orders: { min_rows: 1000 }
      sql:
        - name: no orphan order lines
          query: >-
            select count(*) = 0 from order_lines l
            left join orders o on o.id = l.order_id where o.id is null
```

## 3. A verification

```sh
docker run --rm --no-healthcheck \
  -v /var/run/docker.sock:/var/run/docker.sock \
  --group-add "$(stat -c %g /var/run/docker.sock 2>/dev/null || echo 0)" \
  -v "$PWD/restorecheck.yaml:/etc/restorecheck/restorecheck.yaml:ro" \
  -v "$PWD/backups:/backups:ro" \
  ghcr.io/r671h/restorecheck:latest run
echo "exit code: $?"
```

restorecheck finds the newest matching dump, starts `postgres:17-alpine` in a container that only it can
reach (no published ports, removed afterwards), restores the dump, runs the checks and prints a table:

```text
shop  PASSED  shop-2026-12-01.dump (12.0MB, 3h old)  total 41.2s
check                       result  observed              expected
backup_found                passed  shop-2026-12-01.dump  a matching backup
max_backup_age              passed  3h 2m                 <= 26h
restore_succeeded           passed  restored              restored
min_tables                  passed  12                    >= 5
tables.orders.min_rows      passed  48213                 >= 1000
sql.no orphan order lines   passed  true                  true or a number > 0

1 passed (exit 0)
```

Exit codes: `0` every backup passed, `1` a backup is bad, `2` configuration error, `3` the verification
could not run. `--output json` prints the full report instead.

## Next steps

- Check the file without running anything: `restorecheck validate-config`.
- Run it on a schedule: [systemd timer](deployment/systemd.md), [Docker Compose](deployment/compose.md),
  [Kubernetes](kubernetes.md) or [GitHub Actions](deployment/github-actions.md).
- Get alerted: [notifications](notifications.md), [metrics and alerts](metrics.md).
- Backups in S3, more checks, every setting: [configuration reference](reference/configuration.md).

Without Docker in a container, `pipx install restorecheck` (or `uv tool install restorecheck`) runs the same
commands on a Linux host with Docker Engine.
