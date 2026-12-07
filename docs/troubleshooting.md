# Troubleshooting

Every message below is what restorecheck reports, in the table, the JSON report and the log. Run with
`--log-level debug` for more detail; logs go to stderr, as JSON unless stderr is a terminal.

## The verification could not run (exit 3)

**`Docker is not reachable (DockerException)`**
: restorecheck cannot talk to the Docker API. Check that Docker runs, that the socket is mounted
  (`-v /var/run/docker.sock:/var/run/docker.sock`) and that restorecheck's user may use it: in a container
  `--group-add $(stat -c %g /var/run/docker.sock)`, on a host the `docker` group. `DOCKER_HOST` selects
  another daemon.

**`restored databases are not reachable from a Windows or macOS host`** (or `with Docker Desktop`, `with
rootless Docker`)
: restorecheck runs on the host there, but Docker Desktop and rootless Docker do not route container
  addresses to it. Run restorecheck in a container with the Docker socket mounted: then the database joins
  its network namespace. See the [quick start](quickstart.md).

**`the restore did not finish within 30m`**
: `restore.timeout` covers the download, the image pull, the restore and the checks. Raise it for large
  backups, or speed the restore up: more `cpus` and `memory_limit`.

**`the database container ran out of memory`**
: the tmpfs data directory counts against `memory_limit`. Raise it, or set `restore.tmpfs: false`.

**`cannot pull image postgres:…`**
: the image name is wrong or the registry is unreachable. Pull it once by hand to see Docker's own error.

**`access denied to s3://…`, `bucket … does not exist`, `cannot reach the S3 endpoint`**
: check the credentials (the source's keys or the standard AWS chain), the bucket, `region` and, for MinIO
  and other S3-compatible services, `endpoint_url`.

**`backup … changed while it was being read`**
: the backup job was still writing the newest file. Let the job write to a temporary name and rename it when
  it is done, as the [demo's backup script](https://github.com/r671h/restorecheck/blob/main/examples/compose/backup.sh)
  does; the next run verifies the finished file.

**`the database … is not empty (… objects)`** (`external` engine)
: the DSN points at a database that already holds objects. Point it at an empty database, or let
  restorecheck create its own with `recreate_database: true`.

**`pg_restore not found`** (`external` engine)
: the external engine uses the client tools of the container image. Outside the image, install
  `postgresql-client` of a version at least that of your `pg_dump`.

## The backup is bad (exit 1)

**`backup_found` failed: no backup matches**
: the source found no file matching `pattern`. Patterns are case-sensitive and never cross `/`; for S3
  they apply to the key below `prefix`.

**`the backup could not be restored: could not read from input file: end of file`**
: the dump is truncated: the backup job was killed or ran out of disk while writing it.

**`the backup could not be restored: … unsupported version (1.16) in file header`**
: the dump was written by a newer `pg_dump` than the restore image's PostgreSQL. Use a newer
  `postgres_image`.

**`pg_dump tar format (-Ft) is not supported`** or **`the backup file is empty`**
: write custom-format (`-Fc`) or plain SQL dumps.

**A table or row-count check fails after a clean restore**
: the data is not what the check expects. Look at the observed value in the report: a table that is
  missing, a row count far below yesterday's, or an old newest row in a freshness check usually means the
  dump was taken from the wrong database or a replica that had stopped replicating.

## Warnings

**`role "…" does not exist`**
: the dump assigns objects to a role that the throwaway server does not have. Add it to `restore.roles`, or
  set `no_owner: true` to skip ownership. Warnings do not fail the verification.

**`pg_restore 16 is older than the pg_dump 17 that wrote the backup`** (`external` engine)
: newer objects may be missing from the restore. Use the container image, whose client is the newest major.

## Configuration errors (exit 2)

`restorecheck validate-config` lists every problem with the path to the key, e.g.
`targets[0].assertions.min_tables: must be >= 0`, and never prints secret values.
`environment variable X is not set` means a `${X}` in the file has no value; give it one or a default
with `${X:-default}`.

## serve

**`cannot listen on 0.0.0.0:9187`** (exit 3)
: the port is taken or the address does not exist on the host. Change `metrics.listen`.

**`/readyz` answers 503 `Docker is not reachable`**
: as above for the Docker socket; scheduled runs of docker targets fail until Docker answers.

**`restorecheck_config_reload_success` is 0**
: the last `SIGHUP` found an invalid file; restorecheck keeps the previous configuration. Run
  `restorecheck validate-config` on the file.
