# FAQ

## Does restorecheck make backups?

No. It verifies backups made by anything that writes `pg_dump` output: a cron job, a script, a backup
operator, a managed service's export. Keep the tool that makes your backups; add restorecheck next to it.

## My backup tool already verifies its backups. Why another tool?

Tools such as pgBackRest, Barman or WAL-G check that their backup files are intact: checksums, archive
continuity. That proves the files are the ones that were written, not that they restore into a database
with the data you expect. restorecheck restores the backup and asks the restored database: are the tables
there, with enough rows, with recent data, do your invariants hold? It works the same for every tool that
writes `pg_dump` output. Today that is its limit too: physical backups and point-in-time recovery are on the
[roadmap](PLAN.md), not supported yet.

## Which backup formats work?

`pg_dump` custom format (`-Fc`), plain SQL and gzip-compressed plain SQL; `format: auto` tells them apart by
their first bytes. The directory format and the tar format (`-Ft`) are not supported: use `-Fc`.

## Which PostgreSQL versions?

The restore runs in the PostgreSQL version you choose (`postgres_image`, or the sidecar image in
Kubernetes), which must be at least the version of the `pg_dump` that wrote the backup. The integration tests
cover PostgreSQL 14 to 19. For the most faithful test, use the major version of your production server.

## Does it need much memory?

The throwaway database keeps its data on tmpfs by default, which is fast and counts against
`memory_limit` (default 1 GiB). For larger databases raise `memory_limit` or set `tmpfs: false`, which uses a
Docker volume instead. A container killed for lack of memory is reported with that hint.

## Can it verify several databases?

Yes: one target per database, each with its own source, restore settings and checks. `run` verifies them
one after another; `serve` schedules each on its own and runs `serve.max_concurrent` at a time; the Helm
chart creates a CronJob per target.

## Can it run without Docker?

With the `external` engine it restores into a PostgreSQL you provide, using its own `pg_restore` and `psql`.
That is how the Helm chart works: PostgreSQL runs as a sidecar in the same pod. The engine refuses a database
that is not empty, so it cannot restore into a live database by mistake.

## Is restored data ever sent anywhere?

No. Reports, metrics, logs and notifications contain counts, ages, sizes and check names, never row values;
restore errors are stripped of the lines that quote data. The throwaway database is removed after the run.
See the [security model](security.md).

## How do I know restorecheck itself is still running?

Alert on missing results, not only on failures: `RestoreCheckNotRunning` fires when no metrics arrive for 15
minutes or a target has not been verified for 26 hours. With cron, a dead man's switch (healthchecks.io and
similar) on the exit code works too.
