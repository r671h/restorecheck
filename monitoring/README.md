# Monitoring bundle

Alert rules and a Grafana dashboard for the metrics restorecheck exports (SPEC section 8). They work
the same whether Prometheus scrapes `restorecheck serve`, reads the node_exporter textfile written by
`restorecheck run`, or reads the Pushgateway.

| File | What it is |
|---|---|
| [`prometheus/alerts.yml`](prometheus/alerts.yml) | Prometheus alert rules, with a runbook in every alert |
| [`prometheus/alerts.test.yml`](prometheus/alerts.test.yml) | `promtool` unit tests for the rules |
| [`grafana/restorecheck.json`](grafana/restorecheck.json) | Grafana dashboard (uid `restorecheck`) |

## Alerts

| Alert | Fires when | Severity |
|---|---|---|
| `RestoreCheckFailed` | the last verification of a target failed: the backup is bad | critical |
| `RestoreCheckError` | the last verification could not finish (Docker, storage, timeout): the backup is not verified | warning |
| `BackupTooOld` | the newest backup seen is older than 26 hours, counted up to now | warning |
| `NoSuccessfulRestoreIn48h` | no verification of a target passed in 48 hours | critical |
| `RestoreCheckNotRunning` | no restorecheck metrics for 15 minutes (`reason="no_metrics"`), or a target was not verified for 26 hours (`reason="stale"`) | warning |

Load the rules with `rule_files` in `prometheus.yml`, or wrap the `groups` in a `PrometheusRule` for the
Prometheus Operator. `make test-rules` checks and tests them with `promtool`.

The thresholds assume a daily backup and a daily verification. For other rhythms, change `26 * 3600` and
`48 * 3600` in `alerts.yml` (and the expected values in `alerts.test.yml`). For one target with another
rhythm, add a matcher such as `{target!="weekly-archive"}` to the rules and a copy of them for that target.
The `max_backup_age` check of a target fails its verification itself, so `RestoreCheckFailed` also covers
a per-target age limit.

`NoSuccessfulRestoreIn48h` needs the time of the last success: `serve` keeps it while it runs and reads it
from the state file after a restart; `run` needs `state.path` to carry it from one run to the next. A target
that never passed has no such time, so this alert stays silent for it; `RestoreCheckFailed` or
`RestoreCheckError` fires instead.

## Dashboard

Import `grafana/restorecheck.json` (Dashboards, New, Import) or provision it from a file, as the
[Compose demo](../examples/compose) does. It asks for a Prometheus data source and offers a `target`
filter. Panels:

- passing, failed and unverifiable targets, the oldest last success, notification errors;
- a status table per target: status, last run, last success, backup age and size, restore duration;
- backup age over time with the 26 hour line;
- restore duration and the daily 95th percentile of whole verifications;
- the checks that did not pass, and verifications by result.
