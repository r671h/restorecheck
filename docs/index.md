# restorecheck

**A backup is only as good as the last time it was restored.** Most teams find out that their
`pg_dump` cron job wrote empty, truncated or incomplete files on the day they need one.
restorecheck finds out every day instead: it restores the newest backup into a throwaway
PostgreSQL, checks the restored data and reports the result.

It does not make backups. It verifies the ones you already have, whichever tool writes them.

```mermaid
flowchart LR
    source[("Backups<br/>local directory or S3")] -->|newest file| rc[restorecheck]
    rc -->|restore| db[("Throwaway PostgreSQL<br/>container or sidecar")]
    rc -->|checks: tables, rows, freshness, SQL| db
    rc --> out["Exit code · JSON report<br/>Prometheus metrics · notifications"]
```

## What it checks

- the newest backup exists, is not too old and did not shrink suspiciously;
- it restores without errors into the PostgreSQL version you choose;
- the restored database has the tables, row counts and recent data you expect;
- your own SQL assertions hold (no orphaned rows, balanced totals).

A bad backup exits with code 1, fires the `RestoreCheckFailed` alert and notifies Telegram, Slack or
a webhook. A verification that could not run (Docker down, S3 unreachable) exits with code 3, so the two
are never confused.

## Where it runs

| | How | Guide |
|---|---|---|
| cron, systemd, CI | `restorecheck run`: one verification, the result as exit code | [systemd timer](deployment/systemd.md), [GitHub Actions](deployment/github-actions.md) |
| a container | `restorecheck serve`: schedules, `/metrics`, `/healthz` | [Docker Compose](deployment/compose.md) |
| Kubernetes | a CronJob per target with PostgreSQL as a sidecar | [Kubernetes and Helm](kubernetes.md) |

Start with the [quick start](quickstart.md); every setting is in the
[configuration reference](reference/configuration.md).
