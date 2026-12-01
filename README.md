# restorecheck

`restorecheck` proves that database backups can actually be restored. On a schedule it takes the
latest PostgreSQL backup made by any tool (a `pg_dump` cron job, a script, a backup operator), restores it
into a throwaway PostgreSQL instance, runs checks against the restored data, removes the instance and
reports the result as an exit code, a JSON report, Prometheus metrics and notifications. It does not make
backups; it verifies the ones you already have.

> **Work in progress.** Nothing here is ready for use yet. The requirements are in
> [docs/SPEC.md](docs/SPEC.md) and the roadmap is in [docs/PLAN.md](docs/PLAN.md).

## License

Copyright 2026 Ruslan Hryshchenko. Licensed under the [Apache License 2.0](LICENSE).
