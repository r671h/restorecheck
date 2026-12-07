# restorecheck

[![CI](https://github.com/r671h/restorecheck/actions/workflows/ci.yml/badge.svg)](https://github.com/r671h/restorecheck/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/r671h/restorecheck)](https://github.com/r671h/restorecheck/releases)
[![Image](https://img.shields.io/badge/image-ghcr.io%2Fr671h%2Frestorecheck-blue)](https://github.com/r671h/restorecheck/pkgs/container/restorecheck)
[![PyPI](https://img.shields.io/pypi/v/restorecheck)](https://pypi.org/project/restorecheck/)
[![License](https://img.shields.io/github/license/r671h/restorecheck)](https://github.com/r671h/restorecheck/blob/main/LICENSE)

Backups fail silently: a `pg_dump` cron job keeps writing files long after they stopped being restorable,
truncated by a full disk or taken from a replica that stopped replicating. Teams find out on the day they need
one. **restorecheck restores your newest PostgreSQL backup into a throwaway database every day, checks the
restored data and tells you when a backup is bad**, through exit codes, Prometheus metrics and notifications.

It does not make backups; it verifies the ones you already have, whichever tool writes them.

<!--
Demo GIF: record it from the Compose demo with vhs (https://github.com/charmbracelet/vhs):
  cd examples/compose && docker compose up -d --build && cd ../..
  vhs docs/demo.tape          # writes docs/demo.gif
or with asciinema (asciinema rec, then agg demo.cast docs/demo.gif). Then replace this comment with:
  ![restorecheck catches a truncated backup](docs/demo.gif)
-->

**Documentation: <https://r671h.github.io/restorecheck/>**

## Quick start

You need Docker and a dump made with `pg_dump` (custom format, plain SQL or gzip-compressed plain SQL).

```sh
mkdir -p backups && pg_dump -Fc -d shop -f backups/shop-$(date +%F).dump

cat > restorecheck.yaml <<'EOF'
version: 1
targets:
  - name: shop
    source: {type: local, path: /backups, pattern: "shop-*.dump"}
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

docker run --rm --no-healthcheck \
  -v /var/run/docker.sock:/var/run/docker.sock \
  --group-add "$(stat -c %g /var/run/docker.sock 2>/dev/null || echo 0)" \
  -v "$PWD/restorecheck.yaml:/etc/restorecheck/restorecheck.yaml:ro" \
  -v "$PWD/backups:/backups:ro" \
  ghcr.io/r671h/restorecheck:latest run
echo "exit code: $?"   # 0 passed, 1 a backup is bad, 2 configuration error, 3 could not verify
```

restorecheck finds the newest matching dump, restores it into a PostgreSQL container that only it can reach
(no published ports, removed afterwards), runs the checks and prints a table per target. The
[quick start](https://r671h.github.io/restorecheck/quickstart/) explains each step;
[`examples/compose`](https://github.com/r671h/restorecheck/tree/main/examples/compose) is a complete demo with Prometheus, Grafana and a broken backup.

## How it works

```mermaid
flowchart LR
    subgraph sources [Backups]
        local[(local directory)]
        s3[(S3 / MinIO)]
    end
    subgraph rc [restorecheck]
        find[find the newest backup] --> restore[restore] --> checks[run the checks]
    end
    subgraph engine [throwaway PostgreSQL]
        container[(Docker container)]
        sidecar[(pod sidecar)]
    end
    sources --> find
    restore --> engine
    checks --> engine
    checks --> outputs[exit code · JSON report · Prometheus · Telegram, Slack, webhook]
```

Run it once from cron, systemd or CI (`restorecheck run`), as a daemon with its own scheduler and `/metrics`
(`restorecheck serve`), or as Kubernetes CronJobs from the [Helm chart](https://github.com/r671h/restorecheck/tree/main/charts/restorecheck), where
PostgreSQL runs as a sidecar of each run's pod and no Docker socket is needed.

## Features

- **Sources**: a local directory or any S3-compatible bucket; the newest file matching a glob.
- **Formats**: `pg_dump` custom, plain SQL and gzip-compressed plain SQL, detected automatically.
- **Restore** into the PostgreSQL version you choose: a throwaway container with resource limits and no
  published ports, or a PostgreSQL you provide (a Kubernetes sidecar) that must be empty.
- **Checks**: backup age and size, a size drop since the last good backup, table count, row counts, the age
  of the newest row, and your own SQL assertions, each in a read-only transaction with a time limit.
- **Results**: exit codes that tell a bad backup (1) from a verification that could not run (3); a JSON
  report; Prometheus metrics by scrape, node_exporter textfile or Pushgateway; Telegram, Slack and signed
  webhooks.
- **Operations**: alert rules with runbooks and `promtool` tests, a Grafana dashboard, a Helm chart, a
  signed multi-arch image with SBOM and provenance.
- **Safety**: never writes to a backup source, never restores into a database it did not create (or that is
  not empty), never logs secrets or restored data, removes everything it creates.

## How it compares

| | Checks the backup files | Restores the backup | Checks the restored data | Works with any `pg_dump` |
|---|---|---|---|---|
| Backup tools' built-in checks (pgBackRest `verify`, `barman check`, WAL-G `wal-verify`) | yes | no | no | no, their own backups |
| A restore script in cron | sometimes | yes | what you write | yes |
| Managed restore testing (e.g. AWS Backup restore testing) | n/a | yes | no, unless you add your own validation | no, the service's snapshots |
| restorecheck | yes (exists, age, size) | yes | yes | yes |

Backup tools verify that their files are intact, which matters and which restorecheck does not replace.
restorecheck answers the next question: does the backup restore, and is the data in it what you expect? It
handles logical backups (`pg_dump`) today; physical backups and point-in-time recovery (pgBackRest, WAL-G)
are on the [roadmap](https://github.com/r671h/restorecheck/blob/main/docs/PLAN.md#later).

## Install

| | |
|---|---|
| Container image | `ghcr.io/r671h/restorecheck` (amd64, arm64), [signed](https://github.com/r671h/restorecheck/blob/main/docs/releasing.md#verifying-a-release) |
| Python package | `pipx install restorecheck` or `uv tool install restorecheck` |
| Helm chart | `oci://ghcr.io/r671h/charts/restorecheck` |

## Documentation

- [Configuration reference](https://r671h.github.io/restorecheck/reference/configuration/)
- Deployment: [systemd](https://r671h.github.io/restorecheck/deployment/systemd/),
  [Docker Compose](https://r671h.github.io/restorecheck/deployment/compose/),
  [Kubernetes](https://github.com/r671h/restorecheck/blob/main/docs/kubernetes.md), [GitHub Actions](https://r671h.github.io/restorecheck/deployment/github-actions/)
- [Metrics and alerts](https://r671h.github.io/restorecheck/metrics/),
  [notifications](https://r671h.github.io/restorecheck/notifications/),
  [security model](https://r671h.github.io/restorecheck/security/),
  [troubleshooting](https://r671h.github.io/restorecheck/troubleshooting/)
- [Specification](https://github.com/r671h/restorecheck/blob/main/docs/SPEC.md), [releasing](https://github.com/r671h/restorecheck/blob/main/docs/releasing.md), [contributing](https://github.com/r671h/restorecheck/blob/main/CONTRIBUTING.md)

## License

Copyright 2026 Ruslan Hryshchenko. Licensed under the [Apache License 2.0](https://github.com/r671h/restorecheck/blob/main/LICENSE).
