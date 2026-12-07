# restorecheck: specification

## 1. Problem
Backups are usually monitored by "the backup job exited 0". That proves the dump command ran, not that the
backup can be restored or that it contains the data it should. Teams find out on the day they need it.

`restorecheck` restores the latest backup into a throwaway database on a schedule, checks the result and
reports it in a way that fits existing monitoring (Prometheus, alerts, chat notifications, CI exit codes).

## 2. Users and scope
- Admins and DevOps engineers of small and medium teams who back up PostgreSQL with `pg_dump` (scripts,
  cron jobs, Kubernetes CronJobs, other tools that produce pg_dump files).
- v0.x scope: **PostgreSQL logical backups** (`pg_dump` custom format `-Fc`, plain SQL `.sql`,
  gzip-compressed plain SQL `.sql.gz`). Physical backups (pgBackRest, WAL-G) and MySQL are later (section 12).
- Non-goals: making backups, storing backups, a web UI, multi-tenant SaaS.

## 3. How it runs
| Mode | Command | Use |
|---|---|---|
| One-shot | `restorecheck run [--target NAME]... [--output table\|json] [--fail-fast] [--config FILE]` | cron, CI, Kubernetes CronJob; result as exit code. `--target` repeats; an unknown name is a configuration error (exit 2). `--fail-fast` stops after the first target that does not pass. The report goes to stdout, logs to stderr |
| Daemon | `restorecheck serve [--config FILE]` | long-running container with a built-in scheduler and `/metrics` (section 9); exit 0 after a graceful shutdown, 2 for a configuration or `TZ` error at start, 3 if `metrics.listen` cannot be bound |
| Config check | `restorecheck validate-config [--config FILE]` | CI, before deploying a config; prints a short summary of the targets |
| Config schema | `restorecheck schema` | prints the JSON Schema of the config file for editors and linters |
| Cleanup | `restorecheck cleanup [--older-than 1h] [--dry-run]` | removes leftover containers, networks and volumes labelled `restorecheck.managed=true`; `--older-than` keeps recent ones (e.g. a restore running in another process); exit 3 if Docker is unreachable |
| Version | `restorecheck version` | |

Config file: `--config`, else `$RESTORECHECK_CONFIG`, else `./restorecheck.yaml`.
`run`, `serve`, `validate-config` and `cleanup` also take `--log-level debug|info|warning|error`
(`$RESTORECHECK_LOG_LEVEL`, default `info`) and `--log-format auto|json|console` (`$RESTORECHECK_LOG_FORMAT`,
default `auto`). Options follow the command name: `restorecheck run --config FILE`.

### Exit codes (`run`)
| Code | Meaning |
|---|---|
| 0 | every selected target passed |
| 1 | at least one target ran and failed a check (the backup is bad) |
| 2 | configuration error (nothing ran) |
| 3 | infrastructure error: the check could not be performed (Docker unreachable, S3 down, timeout). The backup may be fine; the verification is not. |
If both 1 and 3 happen in one run, exit 1 (a proven bad backup is the more important signal).

## 4. Configuration (YAML)
```yaml
version: 1

defaults:
  restore:
    engine: docker
    postgres_image: postgres:17-alpine
    timeout: 30m
    memory_limit: 1g
    cpus: 1.0

targets:
  - name: shop-db
    schedule: "0 4 * * *"            # used by `serve`; ignored by `run`
    source:
      type: s3
      bucket: backups
      prefix: shop/
      pattern: "shop-*.dump"         # glob on the object name
      endpoint_url: ${S3_ENDPOINT}   # optional, for MinIO / Hetzner / Wasabi
      region: eu-central-1
      # credentials: standard AWS env vars or ${VAR} here
    format: auto                     # auto | custom | plain | plain-gzip
    restore:
      postgres_image: postgres:16-alpine
      database: shop
      roles: [shop_app, shop_readonly]   # created before restore so ownership/grants do not fail
    assertions:
      max_backup_age: 26h
      min_backup_size: 10MB
      max_size_drop_percent: 50        # vs. the previous successful run (needs state, section 7)
      min_tables: 10
      tables:
        orders: { min_rows: 1000 }
        customers: { min_rows: 100 }
      freshness:
        - table: orders
          column: created_at
          max_age: 48h
      sql:
        - name: no orphan order lines
          query: "select count(*) = 0 from order_lines l left join orders o on o.id = l.order_id where o.id is null"

  - name: wiki-db
    source:
      type: local
      path: /backups/wiki
      pattern: "*.sql.gz"
    assertions:
      min_tables: 5

notifications:
  on: failure                         # failure | always | change (only when the status flips)
  telegram:
    bot_token: ${TELEGRAM_BOT_TOKEN}
    chat_id: ${TELEGRAM_CHAT_ID}
  slack:
    webhook_url: ${SLACK_WEBHOOK_URL}
  webhook:
    url: ${WEBHOOK_URL}               # POSTs the JSON report

metrics:
  listen: 0.0.0.0:9187                # serve: /metrics, /healthz, /readyz
  textfile: /var/lib/node_exporter/restorecheck.prom   # optional, written after every run
  pushgateway: ${PUSHGATEWAY_URL}     # optional, pushed after every run

state:
  path: /var/lib/restorecheck/state.json   # optional; enables size-drop and change notifications

report:
  json_path: /var/lib/restorecheck/last-report.json   # optional

serve:                                # `restorecheck serve` only (section 9)
  max_concurrent: 1                   # restores running at the same time
  shutdown_grace: 5m                  # SIGTERM waits this long for running restores

# api:                                # POST /run/{target} on metrics.listen; off by default
#   enable_trigger: true
#   token: ${RESTORECHECK_API_TOKEN}  # bearer token, at least 16 characters
```
Rules:
- `${VAR}` is replaced from the environment; a missing variable is a config error naming the variable
  and where it is used (not its value). `${VAR:-default}` uses `default` when `VAR` is unset or empty;
  `$${` writes a literal `${`. Only string values are interpolated, never keys, and the result cannot
  change the YAML structure.
- An empty string in an optional field means "not set", so `endpoint_url: ${S3_ENDPOINT:-}` switches
  the setting off when the variable is empty.
- YAML booleans are only `true` and `false` (YAML 1.2): `on`, `off`, `yes`, `no` are plain strings,
  which keeps `notifications.on` a key. Duplicate keys are an error.
- Durations: a whole number and a unit `s`, `m`, `h` or `d` (`30s`, `10m`, `26h`, `7d`), greater than
  zero. Sizes: 1024-based, `500KB`, `10MB`, `2GB`, `1TB`, also written `1g`, `2GiB` or `1.5g`; a bare
  integer is a number of bytes.
- `schedule`: standard 5-field cron or a macro such as `@daily`.
- Target names: `[a-z0-9-]+`, unique. At least one target. Unknown keys are an error (typos must not
  pass silently).
- `defaults` are merged into every target; the target wins. Mappings merge recursively, lists are
  replaced. When defaults and a target give a different `source.type` or `restore.engine`, the
  target's block replaces the default one. `name` is not allowed in `defaults`. An error in a value
  taken from `defaults` is reported once, at its place in `defaults`.
- Errors list every problem with the path to the key, e.g.
  `targets[1].assertions.tables.orders.min_rows: must be >= 0`; they never contain values.
- Credentials are secret fields (S3 keys, `dsn`, bot token, webhook URLs, Pushgateway URL, API token)
  and never appear in logs, reports or errors.

Defaults and keys not shown in the example:
- `restore.engine` defaults to `docker`; `restore.database` defaults to `restorecheck`;
  `restore.tmpfs: true` keeps the throwaway database on tmpfs (§6); `restore.no_owner: false` restores object
  ownership (set `true` to skip it).
- `external` engine: `dsn` (required), `timeout`, `roles`, `no_owner: false`, `allow_non_empty: false`,
  `recreate_database: false` (§6).
- `local` source: `in_place: false` (read the file where it is instead of copying it).
- `s3` source: `access_key_id`, `secret_access_key` (set together), `session_token`.
- `assertions.tables.<name>.estimate: false` (§7); table names may carry a schema (`public.orders`).
- `assertions.statement_timeout: 5m`: limit for every query a check runs (§7).
- `notifications.webhook.secret`: HMAC key for signing the webhook body (§8).
- `serve: {max_concurrent: 1, shutdown_grace: 5m}` and `api: {enable_trigger: false, token}`; the token
  must be at least 16 characters when the trigger is enabled (§9).

## 5. Sources
Common interface: `latest() -> BackupRef(name, size, modified_at, location) | NoBackupFound` and
`fetch(ref, dest_dir) -> Path`. Sources are read-only.
- `local`: a directory; the newest regular file whose name matches `pattern` by modification time (not
  recursive). Symlinks are followed only if they resolve inside the directory; others are ignored with a
  warning. `fetch` copies the file into the run directory, or with `in_place: true` uses it where it is.
  A missing or unreadable directory is an infrastructure error (exit 3).
- `s3`: newest object under `prefix` whose key, relative to the prefix, matches `pattern`, by
  `LastModified`; keys ending in `/` are ignored. Pagination for prefixes with more than 1000 objects;
  streamed download. Works with any S3-compatible endpoint (path-style addressing when `endpoint_url` is
  set). Credentials from the source config or the standard AWS chain. Timeouts: connect 10 s, read 60 s;
  up to 5 attempts with standard retries. Only `ListObjectsV2` and `GetObject` are called.
- Patterns are shell globs, case-sensitive; `*`, `?` and `[...]` never match `/`, so `*.dump` does not
  reach into sub-folders. When several backups have the same modification time, the greatest name wins
  (timestamped names sort by time; S3 times have whole-second precision).
- `fetch` checks that the backup did not change since it was listed (size and time for local files; size and
  an `If-Unmodified-Since` condition for S3). A changed backup, typically one still being written, is an
  infrastructure error (exit 3): the next run verifies the finished file. Files are created with mode 0600
  inside the private run directory (0700), which the caller removes after the run, also on failure.
- Later: `restic`, `http`, `sftp` (section 12). Adding a source must not touch other modules.

No matching backup is a **failed check** (exit 1), not an infrastructure error: "there is no backup" is the
worst possible backup state. Sources report it as the `NoBackupFound` result, not as an exception. Source
errors never contain credentials or endpoint URLs.

## 6. Restore engines
Common interface: `restore(backup_file, format, options) -> RestoredDatabase` (a context manager that yields
a connection DSN and always cleans up).
- `docker` (default): starts `postgres_image` with a random password, labels `restorecheck.managed=true`,
  `restorecheck.run_id` and `restorecheck.target`, no published ports, memory/CPU limits (`pids_limit` 1024,
  `no-new-privileges`, all capabilities dropped except the five the image's entrypoint needs) and the data
  directory (`PGDATA`, set by the tool so every image version behaves the same) on tmpfs, or on a labelled
  volume with `tmpfs: false`. tmpfs counts against `memory_limit`; a container killed for lack of memory is
  an infrastructure error (exit 3) with that hint. Durability settings (`fsync`, `synchronous_commit`,
  `full_page_writes`) are off: the database lives for one run. Waits for readiness (`pg_isready` over TCP),
  creates the configured roles (`NOLOGIN`), streams the backup into the container and restores **inside that
  container**, so the client version always matches the server and the tool image needs no PostgreSQL client:
  - custom: `pg_restore --dbname <database> [--no-owner]`
  - plain: `psql -X -q -f <file>`; plain-gzip: `gunzip -c <file> | psql ...` with `pipefail`
  None of them stops at the first error; all errors are classified (below). `no_owner: true` skips restoring
  object ownership.
- How the tool reaches the throwaway database, without publishing a port:
  - **restorecheck in a container** with the Docker socket mounted (`-v /var/run/docker.sock:/var/run/docker.sock`,
    as in the compose demo): the database container joins the network namespace of restorecheck's container
    (`network_mode: container:<id>`, the id is read from `/proc/self/mountinfo`) and listens on `127.0.0.1` at a
    random port. Nothing else can reach it. Works on any OS, including Docker Desktop.
  - **restorecheck on a Linux host** with Docker Engine: the database gets a private bridge network for the run
    (`restorecheck-<target>-<run>`, labelled, removed afterwards) and is reached at its container IP; a TCP
    connection proves it before it is used.
  - **restorecheck on a Windows or macOS host, or with Docker Desktop or rootless Docker**: container IPs are not
    reachable from the host, so the run stops before any container is created (exit 3) and the message explains
    how to run restorecheck in a container.
- `external`: restores into a PostgreSQL the user provides (`dsn: ${RESTORE_DSN}`, a URI or `key=value` string),
  e.g. a sidecar in the same Kubernetes pod. Uses `pg_restore`/`psql` from the tool image (exit 3 if they are
  missing); the password reaches them through `PGPASSWORD`, never the command line, and other `PG*` variables
  of the environment are not passed on. plain-gzip is decompressed by restorecheck and fed to `psql`, without
  a shell. Every connection has a 10 s connect timeout.
  - The DSN must name the database; `template0` and `template1` are refused, and with `recreate_database: true`
    also `postgres` (configuration error, exit 2).
  - Refuses a database that holds any object outside the system schemas (tables, views, sequences, schemas,
    functions, types, extensions other than plpgsql) unless `allow_non_empty: true` (exit 3, nothing restored).
  - `recreate_database: true` drops the database (`WITH (FORCE)` from PostgreSQL 13), creates it from
    `template0` before the run and drops it again afterwards, so no restored data stays on the server.
  - The configured roles are created (`NOLOGIN`) on the server before the restore.
  - Warnings (reported with the result): the client is older than the `pg_dump` that wrote the backup, or the
    server is older than the one the backup was taken from (read from the archive's table of contents or
    the plain dump's header).
  - The timeout covers the restore and the checks; on expiry the client tool is killed (exit 3).
- Format `auto`: detect by magic bytes (`PGDMP` = custom; gzip magic = plain-gzip; otherwise plain SQL). An
  empty file and the tar format (`pg_dump -Ft`) cannot be restored (failed check, exit 1).
- Restore errors: every `ERROR` of `pg_restore`/`psql` is classified. Missing roles, extension problems,
  `schema "public" already exists` and parameters only newer servers know (e.g. `transaction_timeout` written by
  a newer `pg_dump`) are warnings, reported with the result; anything else, or a failing tool (invalid
  archive, broken gzip stream), fails the restore (exit 1). The summary in the report keeps at most 10
  distinct messages: DETAIL, CONTEXT, `Command was:` and similar lines are dropped and quoted values masked,
  because they can contain restored data.
- The restore timeout (`restore.timeout`) starts before the image pull and also covers the checks run on
  the restored database; on expiry the container is stopped and removed and the run is an infrastructure
  error (exit 3). Containers, networks and volumes are removed in every case (success, error, timeout,
  Ctrl+C); what a killed process leaves behind, `restorecheck cleanup` removes.

## 7. Checks (assertions)
Each assertion yields `name, status, observed value, expected, message`, where status is `passed`, `failed`
(the backup does not meet it) or `error` (it could not be evaluated: statement timeout, lost connection, a broken
SQL assertion). All configured assertions run even if one fails (the report shows everything), except that no
database check runs after a failed restore; the backup checks are evaluated before the restore and stay in the
report. A target is `failed` (exit 1) if any assertion failed, else `error` (exit 3) if any assertion errored or the
target could not be verified (source, Docker, timeout), else `passed`. Targets run one after another; one target
never stops the others unless `--fail-fast` is given.
Built-in, with the names used in reports and metrics:
- `backup_found` (implicit), `restore_succeeded` (implicit)
- `max_backup_age` (age = now minus the backup's modification time), `min_backup_size`, `max_size_drop_percent`
  (against the backup of the last *successful* run; without `state.path` or an earlier success it passes with a
  note in the message)
- `min_tables` (user tables, excluding `pg_catalog` / `information_schema`)
- `tables.<name>.min_rows` (exact `count(*)`; `estimate: true` runs `ANALYZE` on the table first, because a
  restore leaves no statistics, then uses `pg_class.reltuples`). A missing table fails the check.
- `freshness.<table>.<column>`: `max(column)` not older than `max_age`; `timestamp` without time zone is read as
  UTC and `date` as midnight UTC. An empty table fails; only the age is reported, never the value.
- `sql.<name>`: a query returning one value; `true` or a number `> 0` passes, `false`, `0`, a negative number or
  `NULL` fails; any other shape is an error.
Every query runs in its own read-only transaction (except the `ANALYZE` of `estimate`) with `SET LOCAL
statement_timeout` = `assertions.statement_timeout` (default `5m`). Identifiers from the configuration are quoted
with `psycopg.sql.Identifier`; quoted values in database error messages are masked in the report.
State file (optional, `state.path`): `{"state_version": 1, "targets": {name: {last_status, last_run_at,
last_backup: {name, size}, last_success: {at, backup_size}}}}`, rewritten atomically (temporary file, fsync,
rename) after every target. A missing or unreadable file is logged and treated as empty; a failed write is logged
and does not change the exit code.
Timeout: `restore.timeout` covers the whole target: the download first, the rest goes to the restore and the
checks.

## 8. Outputs
**JSON report** (stdout with `--output json`, and `report.json_path`, written atomically): run id, tool version,
start/end time, overall status and exit code, per target: backup ref (name, location, size, modification time,
age), durations, warnings, assertions, status (`passed` | `failed` | `error`), error message, the previous run's
status and the time of the last success. The document follows [`docs/report.schema.json`](report.schema.json)
(`report_version: 1`; only incompatible changes raise the version).

All outputs below run after the run is finished, in this order: report file, notifications, textfile, Pushgateway.
Each failure is logged and the remaining outputs still run; **outputs never change the exit code**.

**Human output** (default on a TTY): a short table per target.

**Logs** go to stderr, so stdout carries only the report. With `--log-format auto` they are JSON when stderr
is not a terminal (containers, CI, cron) and human-readable console output when it is. Secret values (keys
such as `password`, `token`, `dsn`) and passwords inside URLs are redacted before an event is written.

**Prometheus metrics** (prefix `restorecheck_`, label `target`):
| Metric | Type |
|---|---|
| `restorecheck_last_run_timestamp_seconds` | gauge |
| `restorecheck_last_run_success` (1/0) | gauge |
| `restorecheck_last_success_timestamp_seconds` | gauge |
| `restorecheck_last_run_status{status}` (passed/failed/error, one-hot) | gauge |
| `restorecheck_backup_age_seconds` | gauge |
| `restorecheck_backup_size_bytes` | gauge |
| `restorecheck_restore_duration_seconds` | gauge |
| `restorecheck_run_duration_seconds` | histogram |
| `restorecheck_assertion_success{assertion}` | gauge |
| `restorecheck_runs_total{result}` | counter |
| `restorecheck_build_info{version}` | gauge |
| `restorecheck_notification_errors_total{channel}` (no `target` label) | counter |
| `restorecheck_config_reload_success` (`serve` only, no `target` label) | gauge |
The metrics live in a registry of their own: no process or Python runtime metrics and no `_created` series.
`restorecheck_assertion_success` is 1 only for `passed` (0 for `failed` and `error`); series of checks removed
from the configuration disappear. `restorecheck_last_success_timestamp_seconds` comes from the state file, so
across separate `run` invocations it needs `state.path`. `serve` exposes the metrics on `metrics.listen`. After
every run, `run` and `serve` write a node_exporter textfile (temporary file and rename) and/or push to a
Pushgateway when these are configured; collect the metrics one way only, or every series reaches Prometheus
twice. The Pushgateway gets one group per target
(`job="restorecheck"`, grouping key `target`), each push replacing that target's previous one; credentials in the
Pushgateway URL are sent as a Basic authorization header and never logged. Notification errors are not pushed,
as every group would repeat them.

**Notifications**: Telegram (Bot API `sendMessage`, HTML), Slack (incoming webhook, blocks), generic webhook
(POSTs the JSON report; with `notifications.webhook.secret` the header `X-Restorecheck-Signature: sha256=<hex>` is
the HMAC-SHA256 of the body). One message per run and channel, about the targets the policy selects; no message
when it selects none:
- `on: failure`: targets that did not pass;
- `on: always`: every target;
- `on: change`: targets whose status differs from the previous run's, and a first run that did not pass. Without
  `state.path` there is no previous run: it behaves like `failure` and logs a warning.
Messages are short: target, status, the checks that did not pass (observed against expected), the error, the
backup's name and age, the run id. They are redacted and escaped for the channel; they never contain credentials
or restored data. Requests time out after 10 s and are retried once after a timeout, a network error or a 5xx
answer (4xx is not retried). A notification failure is logged without the URL and counted
(`restorecheck_notification_errors_total{channel}`) but never changes the exit code.

## 9. Daemon mode (`serve`)
- **Schedules**: each target's cron `schedule`, read in the time zone of `TZ` (an IANA name such as
  `Europe/Berlin`, default UTC, so daylight saving time is followed); an unknown zone is a configuration error.
  Targets without a schedule are not run by the scheduler, only by the trigger below. **Missed runs are not made
  up for**: when the process was stopped or the host slept through several occurrences, the target runs once and
  the number of skipped occurrences is logged.
- **One run per target at a time**: a target that is queued or running is not queued again (the skipped
  occurrence is logged). `serve.max_concurrent` (default 1) limits how many restores run at once, because
  restores are heavy; the others wait in a queue. Every run of a target has its own run id and publishes its
  outputs (section 8) when it ends, so `report.json_path` holds the latest run.
- **HTTP** on `metrics.listen` (`[::]:9187` for IPv6):

  | Request | Answer |
  |---|---|
  | `GET /metrics` | the metrics of section 8 |
  | `GET /healthz` | 200 while the process is alive |
  | `GET /readyz` | 200 when Docker answers a ping (asked only if a target uses the docker engine; 5 s timeout, the answer is cached for 10 s); 503 with the reason otherwise and during shutdown |
  | `POST /run/{target}` | 404 unless `api.enable_trigger: true`; 401 without `Authorization: Bearer <api.token>` (compared in constant time); then 404 for an unknown target, 409 if it is queued or running, 503 during shutdown, 202 when queued |

  Other methods get 405 and other paths 404. A client has 10 s to send its request. Requests are logged at
  debug level with method, path and status only, never headers or the query string.
- **Reload** on `SIGHUP` (not on Windows): a valid file replaces targets, schedules (an unchanged schedule keeps
  its next run), checks, outputs and `api` at once; running restores finish with the configuration they started
  with; series of removed targets disappear from `/metrics`. `serve.max_concurrent`, `metrics.listen` and `state`
  only change after a restart, which is logged. An invalid file is logged and the previous configuration stays;
  `restorecheck_config_reload_success` is 0 until a reload succeeds.
- **Graceful shutdown** on `SIGTERM` or `SIGINT`: stop scheduling, drop queued runs, let running restores finish
  within `serve.shutdown_grace` (default 5m), then remove their containers, networks and volumes by run id and
  give the runs up to 30 s to end; such runs are not recorded, exported or notified, since their outcome says
  nothing about the backup. Then stop HTTP and exit 0. A second signal ends the grace period at once. The stop timeout of the container runtime (`docker stop -t`, `terminationGracePeriodSeconds`) must be
  longer than `shutdown_grace`.
- **On start**: remove leftovers of a previous crash as `cleanup` does, but only those older than the longest
  `restore.timeout` of the docker targets plus 5 minutes: younger ones may belong to a `run` in progress. If
  Docker is unreachable, this is logged and `/readyz` reports it. With `state.path`, targets the state file knows
  export their last run at once (`last_run_timestamp_seconds`, `last_run_success`, `last_run_status`,
  `last_success_timestamp_seconds`, `backup_size_bytes`), so a restart does not leave `/metrics` without them
  until each target's next run; the other series follow that run. A reload does the same for targets it adds.

## 10. Distribution
- **PyPI** package `restorecheck` (`pipx install restorecheck`).
- **Container image** `ghcr.io/<owner>/restorecheck` (built from the `Dockerfile`): multi-arch (amd64, arm64),
  Python 3.13 on Debian slim, image size kept small. Signed with cosign (keyless), SBOM attached, scanned by
  Trivy.
  - Runs as the non-root user `restorecheck` (UID and GID 10001) under `tini`; the default command is
    `serve`, the configuration is read from `/etc/restorecheck/restorecheck.yaml` (`RESTORECHECK_CONFIG`).
  - Works with a read-only root filesystem: downloads go to `/tmp` (mount a volume there; a tmpfs keeps the
    whole backup in memory), the state file and the report to a volume such as `/var/lib/restorecheck`, which
    belongs to UID 10001 in the image.
  - The `docker` engine needs the Docker socket and its group: `--group-add <gid of the socket>`.
  - Includes `pg_restore` and `psql` of the newest PostgreSQL major (19) from the PostgreSQL project's Debian
    repository, whose signing key is part of the source tree; the `external` engine needs them.
  - `HEALTHCHECK` asks `/healthz` (`RESTORECHECK_HEALTHCHECK_URL` changes the address); start a one-shot
    `run` with `--no-healthcheck`.
- **Helm chart** `charts/restorecheck` (OCI in GHCR), described in [`docs/kubernetes.md`](kubernetes.md):
  - `mode: cronjob` (default): a CronJob per target running `restorecheck run` (`concurrencyPolicy: Forbid`,
    `backoffLimit: 0`, `activeDeadlineSeconds` from the restore timeout plus 15 minutes); `mode: serve`: one
    Deployment with `restorecheck serve`, a Service and an optional ServiceMonitor.
  - PostgreSQL as a **native sidecar** (init container with `restartPolicy: Always`, Kubernetes 1.29+) with
    its data on an `emptyDir`, listening on 127.0.0.1, and a random password from a Secret the chart
    generates; restorecheck restores into it with the `external` engine (`recreate_database`, a database
    `verify-<target>`), so the Job ends with restorecheck's result.
  - Credentials only from existing Secrets (`env` with `secretKeyRef`); both containers non-root, read-only
    root filesystem, no capabilities, seccomp `RuntimeDefault`, no service account token.
  - Optional PrometheusRule (the alerts of `monitoring/`), Grafana dashboard ConfigMap for the Grafana
    sidecar, a PersistentVolumeClaim for the state files; `values.schema.json`, NOTES and a README from
    helm-docs.
- **Releases** ([`docs/releasing.md`](releasing.md)): release-please turns Conventional Commits into a release
  pull request (version in `pyproject.toml`, `uv.lock` and `Chart.yaml`, `CHANGELOG.md`); merging it publishes
  the image (`X.Y.Z`, `X.Y`, `latest`; Trivy gate on fixable HIGH/CRITICAL, cosign signature, provenance and
  SPDX SBOM attestations), the PyPI package (trusted publishing) and the chart (`oci://ghcr.io/<owner>/charts`,
  signed). A pre-release tag `vX.Y.Z-rc.N` publishes a release candidate without PyPI. Dependabot updates
  dependencies, base image and actions weekly; the latest image is scanned weekly.
- **Examples**: Docker Compose demo in `examples/compose` (PostgreSQL + a backup job + restorecheck serve +
  Prometheus + Alertmanager + Grafana, with a script that breaks a backup), systemd timer, Kubernetes (kind)
  demo, GitHub Actions usage.
- **Monitoring bundle** in `monitoring/`: Grafana dashboard JSON, Prometheus alert rules (`RestoreCheckFailed`,
  `RestoreCheckError`, `BackupTooOld`, `NoSuccessfulRestoreIn48h`, `RestoreCheckNotRunning`) with a runbook in
  each alert and `promtool` unit tests.

## 11. Quality bar
- `mypy --strict`, ruff, unit + integration tests in CI; integration tests against PostgreSQL 14–19.
- End-to-end test in CI: compose demo up, a good backup passes, a deliberately broken backup fails with exit 1
  and the metric shows it.
- Docs site (MkDocs Material on GitHub Pages): quick start in 5 minutes, configuration reference (generated
  from the Pydantic model), deployment guides, metrics reference, FAQ, security notes.

## 12. Later (not v0.x unless agreed)
MySQL/MariaDB (`mysqldump`), pgBackRest and WAL-G physical restores with PITR target time, restic source,
Kubernetes Job engine (no sidecar), comparison of restored row counts with the live database (opt-in, read-only
connection), HTML report.
