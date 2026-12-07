# Metrics and alerts

restorecheck exports the result of every verification as Prometheus metrics, in a registry of its own: no
process or runtime metrics, no `_created` series.

## How Prometheus gets them

| Mode | Setting | Collected by |
|---|---|---|
| `restorecheck serve` | `metrics.listen` (default `0.0.0.0:9187`) | Prometheus scrapes `/metrics` |
| `restorecheck run` from cron or systemd | `metrics.textfile` | node_exporter's textfile collector |
| `restorecheck run` in a Kubernetes CronJob or CI | `metrics.pushgateway` | Prometheus scrapes the Pushgateway |

`serve` writes the textfile and pushes too when they are configured; collect the metrics one way only, or
every series arrives twice. The Pushgateway gets one group per target (`job="restorecheck"`, grouping key
`target`), each push replacing the target's previous one; credentials in its URL are sent as a Basic
authorization header and never logged.

## Metrics

Every series has the label `target`, except the last two.

| Metric | Type | Meaning |
|---|---|---|
| `restorecheck_last_run_timestamp_seconds` | gauge | when the last verification finished |
| `restorecheck_last_run_success` | gauge | 1 if it passed, else 0 |
| `restorecheck_last_run_status{status}` | gauge | 1 for the status of the last verification (`passed`, `failed`, `error`), 0 for the others |
| `restorecheck_last_success_timestamp_seconds` | gauge | when the target last passed; across `run` invocations it needs `state.path` |
| `restorecheck_backup_age_seconds` | gauge | age of the newest backup when it was verified |
| `restorecheck_backup_size_bytes` | gauge | size of the newest backup |
| `restorecheck_restore_duration_seconds` | gauge | how long the last restore took |
| `restorecheck_run_duration_seconds` | histogram | whole verifications, download to clean-up |
| `restorecheck_assertion_success{assertion}` | gauge | 1 if the check passed in the last verification; series of removed checks disappear |
| `restorecheck_runs_total{result}` | counter | verifications by result |
| `restorecheck_build_info{version}` | gauge | always 1 |
| `restorecheck_notification_errors_total{channel}` | counter | notifications that could not be delivered |
| `restorecheck_config_reload_success` | gauge | `serve` only: 1 if the last configuration reload succeeded |

After a restart, `serve` reports the last run of every target the state file knows until the target runs
again.

## Alerts

[`monitoring/prometheus/alerts.yml`](https://github.com/r671h/restorecheck/blob/main/monitoring/prometheus/alerts.yml)
holds the rules, each with a runbook in its annotations, and `promtool` unit tests next to it. The Helm chart
installs them as a PrometheusRule with `prometheusRule.enabled`.

| Alert | Fires when | Severity |
|---|---|---|
| `RestoreCheckFailed` | the last verification failed: the backup is bad | critical |
| `RestoreCheckError` | the last verification could not finish: the backup is not verified | warning |
| `BackupTooOld` | the newest backup is older than 26 hours, counted up to now | warning |
| `NoSuccessfulRestoreIn48h` | no verification passed in 48 hours | critical |
| `RestoreCheckNotRunning` | no restorecheck metrics for 15 minutes, or a target not verified for 26 hours | warning |

The thresholds assume daily backups; the
[monitoring README](https://github.com/r671h/restorecheck/tree/main/monitoring) explains how to change them.

## Dashboard

[`monitoring/grafana/restorecheck.json`](https://github.com/r671h/restorecheck/blob/main/monitoring/grafana/restorecheck.json)
shows the status of every target, backup age, restore and run durations, the checks that did not pass and
the verifications by result. Import it in Grafana, or let the Helm chart create a ConfigMap for the Grafana
sidecar with `dashboard.enabled`.
