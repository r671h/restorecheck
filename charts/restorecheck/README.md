# restorecheck

![Version: 0.1.0](https://img.shields.io/badge/Version-0.1.0-informational?style=flat-square) ![Type: application](https://img.shields.io/badge/Type-application-informational?style=flat-square) ![AppVersion: 0.0.0](https://img.shields.io/badge/AppVersion-0.0.0-informational?style=flat-square)

Prove that database backups can be restored, on a schedule in Kubernetes: restorecheck restores the newest backup of each target into a
throwaway PostgreSQL in the same pod, runs its checks and reports the result.

## How it works

- **`cronjob` mode** (default): one CronJob per target. Each run is a pod with two containers:
  PostgreSQL as a [native sidecar](https://kubernetes.io/docs/concepts/workloads/pods/sidecar-containers/)
  and `restorecheck run`. The sidecar is ready before restorecheck starts and stops when it exits, so the
  Job succeeds when the backup passed its checks and fails when it did not. Nothing outlives the pod:
  the restored data sits in an `emptyDir`.
- **`serve` mode**: one Deployment with `restorecheck serve`, which schedules every target itself and
  serves `/metrics`, `/healthz` and `/readyz`; one PostgreSQL sidecar serves every target, each in a
  database of its own that is dropped after the run.

Both run as non-root users with a read-only root filesystem, no capabilities and the `RuntimeDefault`
seccomp profile; the sidecar listens on the pod's loopback only. Credentials come from existing Secrets
through `env`, never from the values. The architecture and the reasons for it are in
[docs/kubernetes.md](https://github.com/r671h/restorecheck/blob/main/docs/kubernetes.md).

Needs Kubernetes 1.29 or newer.

## Install

```sh
helm install restorecheck charts/restorecheck --namespace restorecheck --create-namespace -f values.yaml
```

A minimal `values.yaml` for backups in S3:

```yaml
targets:
  - name: shop
    schedule: "0 4 * * *"
    source:
      type: s3
      bucket: backups
      prefix: shop/
      pattern: "shop-*.dump"
      region: eu-central-1
    assertions:
      max_backup_age: 26h
      min_tables: 10
    restore:
      roles: [shop_app]
postgres:
  image: postgres:17-alpine   # at least the major version of the pg_dump that wrote the backups
env:
  - name: AWS_ACCESS_KEY_ID
    valueFrom:
      secretKeyRef: { name: backup-reader, key: access-key-id }
  - name: AWS_SECRET_ACCESS_KEY
    valueFrom:
      secretKeyRef: { name: backup-reader, key: secret-access-key }
config:
  metrics:
    pushgateway: http://pushgateway.monitoring:9091
prometheusRule:
  enabled: true
dashboard:
  enabled: true
```

Run a target now and read its result:

```sh
kubectl -n restorecheck create job verify-now --from=cronjob/restorecheck-shop
kubectl -n restorecheck logs -f job/verify-now -c restorecheck
```

## Metrics

CronJob pods end after each run, so their metrics go to a Pushgateway (`config.metrics.pushgateway`);
with `serve`, enable `serviceMonitor` instead. `prometheusRule` and `dashboard` install the alert rules
and the Grafana dashboard of the [monitoring bundle](https://github.com/r671h/restorecheck/tree/main/monitoring).
For the time of the last success to survive between CronJob runs, give the chart a volume for the state
file (`state.existingClaim`).

## Requirements

Kubernetes: `>=1.29.0-0`

## Values

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| affinity | object | `{}` | Affinity of the pods. |
| config | object | `{}` | Further sections of restorecheck.yaml: `notifications`, `metrics` (`pushgateway`, `textfile`), `report`, `api`. `${VAR}` references are read from the container environment. |
| cronjob.activeDeadlineSeconds | int | `nil` | Seconds a run may take before Kubernetes stops it; empty: the target's restore timeout plus 15 minutes for the download and start-up. |
| cronjob.backoffLimit | int | `0` | Retries of a failed run; a failed verification is a result, not something to retry. |
| cronjob.concurrencyPolicy | string | `"Forbid"` | What to do when a run is still going at the next schedule. |
| cronjob.failedJobsHistoryLimit | int | `3` | Failed Jobs kept per CronJob. |
| cronjob.startingDeadlineSeconds | int | `3600` | Seconds after its schedule a missed run may still start. |
| cronjob.successfulJobsHistoryLimit | int | `3` | Successful Jobs kept per CronJob. |
| cronjob.ttlSecondsAfterFinished | int | `nil` | Seconds after which finished Jobs are deleted; empty keeps them for the history limits. |
| dashboard.annotations | object | `{}` | Annotations, e.g. the folder for the Grafana sidecar. |
| dashboard.enabled | bool | `false` | Create a ConfigMap with the Grafana dashboard for the Grafana sidecar. |
| dashboard.labels | object | `{"grafana_dashboard":"1"}` | Labels the Grafana sidecar looks for. |
| defaults | object | `{}` | Settings merged into every target, as the `defaults` of restorecheck.yaml. |
| env | list | `[]` | Extra environment variables of the restorecheck container, e.g. credentials from existing Secrets with `valueFrom.secretKeyRef`. |
| envFrom | list | `[]` | Sources of environment variables for the restorecheck container (`secretRef`, `configMapRef`). |
| fullnameOverride | string | `""` | Overrides the full resource name prefix. |
| image.pullPolicy | string | `"IfNotPresent"` | Image pull policy. |
| image.repository | string | `"ghcr.io/r671h/restorecheck"` | Image repository. |
| image.tag | string | `""` | Image tag; the chart's appVersion when empty. |
| imagePullSecrets | list | `[]` | Secrets for pulling images from private registries. |
| mode | string | `"cronjob"` | How targets run: `cronjob` creates one CronJob per target running `restorecheck run`; `serve` runs one Deployment with `restorecheck serve`, which schedules every target itself and serves /metrics. |
| nameOverride | string | `""` | Overrides the chart name in resource names. |
| nodeSelector | object | `{}` | Node selector of the pods. |
| podAnnotations | object | `{}` | Annotations of the pods. |
| podLabels | object | `{}` | Labels of the pods. |
| postgres.dataInMemory | bool | `false` | Keep the data directory in memory (faster; counts against the memory limit). |
| postgres.dataSizeLimit | string | `"20Gi"` | Size limit of the data directory. |
| postgres.image | string | `"postgres:17-alpine"` | Image of the PostgreSQL sidecar the backups are restored into. Its major version must be at least that of the pg_dump that wrote the backups. In `serve` mode one sidecar serves every target. |
| postgres.resources | object | `{"limits":{"memory":"1Gi"},"requests":{"cpu":"250m","memory":"512Mi"}}` | Resources of the sidecar. |
| postgres.shmSizeLimit | string | `"256Mi"` | Size of /dev/shm, used by parallel queries. |
| postgres.uid | int | `70` | User and group id of `postgres` in the image: 70 in the alpine images, 999 in the Debian ones. |
| prometheusRule.enabled | bool | `false` | Create a PrometheusRule with the restorecheck alerts. |
| prometheusRule.labels | object | `{}` | Extra labels, e.g. the one your Prometheus selects rules by. |
| resources | object | `{"limits":{"memory":"512Mi"},"requests":{"cpu":"100m","memory":"256Mi"}}` | Resources of the restorecheck container. |
| serve.apiTokenSecret | object | `{"key":"token","name":""}` | An existing Secret with the token of `POST /run/{target}` (at least 16 characters); empty leaves the trigger disabled. |
| serve.service.port | int | `9187` | Service port of /metrics, /healthz and /readyz. |
| serve.service.type | string | `"ClusterIP"` | Service type. |
| serve.terminationGracePeriodSeconds | int | `330` | Seconds Kubernetes waits after SIGTERM; longer than `config.serve.shutdown_grace` (5 minutes by default), so running restores can finish. |
| serviceAccount.annotations | object | `{}` | Annotations of the service account, e.g. for IAM roles that read the backups. |
| serviceAccount.create | bool | `true` | Create a service account; restorecheck needs no access to the Kubernetes API. |
| serviceAccount.name | string | `""` | Name of the service account; generated when empty. |
| serviceMonitor.enabled | bool | `false` | Create a ServiceMonitor for the Prometheus Operator (`serve` mode only; CronJobs push to a Pushgateway instead, see `config.metrics.pushgateway`). |
| serviceMonitor.interval | string | `"1m"` | Scrape interval. |
| serviceMonitor.labels | object | `{}` | Extra labels, e.g. the one your Prometheus selects ServiceMonitors by. |
| state.existingClaim | string | `""` | An existing PersistentVolumeClaim for the state file, which keeps the size of the last successful backup and the time of the last success between runs. In `cronjob` mode several targets can run at once, so the claim needs ReadWriteMany unless they share a node. |
| targets | list | `[]` | Targets to verify, as in the `targets` of restorecheck.yaml (name, schedule, source, format, assertions). The chart restores into a PostgreSQL sidecar, so `restore` only takes `timeout`, `roles` and `no_owner`. Per target, `postgres` overrides the sidecar settings below and `resources` those of the restorecheck container. Credentials go into `env` from existing Secrets and are referenced as `${VAR}`. |
| timeZone | string | `""` | Time zone of the schedules (an IANA name). In `cronjob` mode it becomes the CronJobs' `timeZone`, in `serve` mode the `TZ` of restorecheck. |
| tolerations | list | `[]` | Tolerations of the pods. |
| workDirSizeLimit | string | `"20Gi"` | Size limit of /tmp, where backups are downloaded before the restore. |
