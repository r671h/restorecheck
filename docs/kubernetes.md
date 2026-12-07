# restorecheck in Kubernetes

The Helm chart in [`charts/restorecheck`](https://github.com/r671h/restorecheck/tree/main/charts/restorecheck) runs restorecheck without the Docker
socket: instead of starting a throwaway container, each run restores into a PostgreSQL **in its own pod**,
with the `external` restore engine. This page explains how that pod is built and why. The chart's
[README](https://github.com/r671h/restorecheck/blob/main/charts/restorecheck/README.md) lists every value.

## The pod of one run

```
CronJob "restorecheck-shop" (schedule of the target, concurrencyPolicy: Forbid)
└── Job (backoffLimit: 0, activeDeadlineSeconds: restore timeout + 15 minutes)
    └── Pod (restartPolicy: Never, no service account token)
        ├── init container "postgres"   restartPolicy: Always  ← native sidecar
        │     image: postgres:<major>-alpine, listens on 127.0.0.1 only
        │     data: emptyDir (disk or memory), fsync off
        │     startupProbe: pg_isready over TCP
        └── container "restorecheck"    args: run
              config: ConfigMap with this one target
              restore: engine external, dsn postgresql://postgres:${password}@127.0.0.1:5432/verify-shop
              /tmp: emptyDir for the download
```

1. Kubernetes starts the `postgres` init container. Because its `restartPolicy` is `Always`, it is a
   [native sidecar](https://kubernetes.io/docs/concepts/workloads/pods/sidecar-containers/): it keeps
   running, and the next container starts only once its startup probe passes. The probe connects over
   TCP to `127.0.0.1`, because the image's first start runs a temporary server on the socket only, which
   must not count as ready.
2. `restorecheck run` downloads the newest backup into `/tmp`, creates the database `verify-<target>`
   (`recreate_database`), creates the configured roles, restores with `pg_restore` or `psql` from its own
   image, runs the checks and drops the database again.
3. restorecheck exits. Kubernetes stops the sidecar, and the Job is complete: **succeeded** when the
   backup passed (exit 0) and **failed** otherwise (exit 1 for a bad backup, 2 for a configuration error,
   3 when it could not be verified). `backoffLimit: 0` because a failed verification is a result, not a
   transient error to retry.

Nothing outlives the pod: the restored data sits in an `emptyDir` that disappears with it.

## Why a native sidecar

The obvious alternatives each break something:

- **A regular second container** keeps running after restorecheck exits, so the Job never completes;
  making it work needs a shared volume, a "done" file and a wrapper script around PostgreSQL.
- **A PostgreSQL Deployment or StatefulSet shared by all runs** outlives the runs: restored production data
  stays in a long-lived database, every run must clean up after the previous one, and the database is
  reachable over the network. It also ties every target to one PostgreSQL version.
- **The `docker` engine** needs the Docker socket (or a privileged Docker-in-Docker), which is root on the
  node; most clusters rightly forbid it.

The native sidecar gives the lifecycle of the run to Kubernetes: start PostgreSQL, wait until it is ready,
run restorecheck, stop PostgreSQL, report through the Job. It needs Kubernetes 1.29 or newer (the
`SidecarContainers` feature is on by default from 1.29 and generally available from 1.33).

## Security

- Both containers run as non-root users (UID 10001 for restorecheck, the image's `postgres` user for
  PostgreSQL, `postgres.uid`), with a read-only root filesystem, no capabilities, no privilege escalation
  and the `RuntimeDefault` seccomp profile; the writable paths are `emptyDir` volumes with size limits.
- PostgreSQL listens on the pod's loopback only: nothing outside the pod can reach the restored data.
- The pod gets no service account token; restorecheck needs no access to the Kubernetes API.
- The sidecar's password is random, in a Secret the chart generates. Credentials for the backups and the
  notifications come from Secrets you create, through `env` with `secretKeyRef`, and are referenced as
  `${VAR}` in the configuration; the chart never puts them into values or ConfigMaps.
- `enableServiceLinks: false` keeps the environment free of other services' addresses.

## Versions

The sidecar's major version must be at least that of the `pg_dump` that wrote the backup; set
`postgres.image`, or `targets[].postgres.image` per target. restorecheck's own `pg_restore` and `psql`
belong to the newest major (19) and read dumps of every older version. A server older than the database
the backup came from is reported as a warning with the result.

## `serve` mode

With `mode: serve`, the chart runs one Deployment with `restorecheck serve` and one PostgreSQL sidecar for
every target: each run restores into a database of its own (`verify-<target>`), dropped afterwards, so
targets never meet. The Deployment has one replica and the `Recreate` strategy (two processes would verify
every backup twice), `/healthz` as liveness and `/readyz` as readiness probe, and a Service for
`/metrics`, with an optional ServiceMonitor. `terminationGracePeriodSeconds` (330 s) is longer than
`serve.shutdown_grace` (5 minutes), so a restore running during a rollout can finish.

## Metrics and alerts

CronJob pods end after each run, so their metrics would be gone before Prometheus scrapes them: set
`config.metrics.pushgateway`, and each run pushes one group per target. With a Pushgateway, a failed run
replaces the group of the target without a time of last success unless restorecheck has its state file;
give it a volume with `state.existingClaim` (one file per target, so runs of different targets never
write the same file). `prometheusRule.enabled` installs the alert rules of the
[monitoring bundle](https://github.com/r671h/restorecheck/tree/main/monitoring) for the Prometheus Operator, and `dashboard.enabled` a ConfigMap with the
Grafana dashboard for the Grafana sidecar.
