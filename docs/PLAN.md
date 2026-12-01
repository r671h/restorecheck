# restorecheck: work plan

Each phase has a prompt in `prompts/`. Tick a box only when its code, tests and docs are done and
`make check` plus the integration tests pass.

## Phase 1: skeleton (prompt 01)
- [x] `uv` project, `src/restorecheck`, Typer CLI with `version` and stub commands
- [x] ruff, mypy strict, pytest with `integration` marker, pre-commit, Makefile
- [x] GitHub Actions CI: lint, types, unit tests on Python 3.12 and 3.13
- [x] LICENSE (Apache-2.0), README stub, SECURITY.md, CONTRIBUTING.md, .gitignore, .editorconfig

## Phase 2: configuration (prompt 02)
- [x] Pydantic models for the full config in SPEC §4, unknown keys rejected
- [x] `${VAR}` / `${VAR:-default}` interpolation, duration and size parsing
- [x] defaults merging, name and uniqueness validation
- [x] `validate-config` with clear error messages (path to the bad key, no secret values)
- [x] `examples/restorecheck.yaml`, JSON Schema export (`restorecheck schema`)

## Phase 3: sources (prompt 03)
- [ ] `BackupSource` protocol, `local` source, `s3` source (pagination, streaming, custom endpoint)
- [ ] "no backup found" handled as a failed check
- [ ] unit tests + integration tests with MinIO

## Phase 4: docker restore engine (prompt 04)
- [ ] format detection by magic bytes
- [ ] throwaway container lifecycle: labels, limits, no ports, readiness wait, guaranteed cleanup
- [ ] roles creation, restore via `docker exec`, warning vs. error classification
- [ ] timeouts, `cleanup` command
- [ ] integration tests: custom/plain/gzip dumps on PostgreSQL 14–17, corrupt and empty dumps

## Phase 5: checks and `run` (prompt 05)
- [ ] all built-in assertions, SQL assertions in a read-only transaction with statement timeout
- [ ] state file (atomic), size-drop check
- [ ] run orchestration, run id, exit codes from SPEC §3
- [ ] human table output and `--output json`

## Phase 6: outputs (prompt 06)
- [ ] JSON report file
- [ ] Prometheus metrics: textfile (atomic) and Pushgateway
- [ ] notifications: Telegram, Slack, webhook; `failure | always | change`; errors never change the exit code

## Phase 7: `serve` (prompt 07)
- [ ] cron scheduler, per-target lock, `max_concurrent`
- [ ] `/metrics`, `/healthz`, `/readyz`, optional authenticated `POST /run/{target}`
- [ ] graceful shutdown, cleanup on start

## Phase 8: container image and monitoring bundle (prompt 08)
- [ ] Dockerfile (multi-stage, non-root, pg client, small), `.dockerignore`
- [ ] Docker Compose demo with a backup cron, Prometheus, Grafana, Alertmanager
- [ ] Grafana dashboard, alert rules, `promtool` tests in CI
- [ ] end-to-end CI job: good backup passes, broken backup fails

## Phase 9: Kubernetes (prompt 09)
- [ ] `external` engine with the safety checks from SPEC §6
- [ ] Helm chart: CronJob, native sidecar PostgreSQL, Secrets, ServiceMonitor, PrometheusRule, dashboard
- [ ] `helm lint`, chart-testing and a kind end-to-end job in CI

## Phase 10: release pipeline (prompt 10)
- [ ] release-please (Conventional Commits → version, changelog, GitHub release)
- [ ] multi-arch image to GHCR, Trivy scan (fail on HIGH/CRITICAL with a fix), SBOM, cosign signing
- [ ] PyPI publishing with trusted publishing (no token)
- [ ] Helm chart to GHCR as OCI
- [ ] Dependabot (pip/uv, GitHub Actions, Docker)

## Phase 11: documentation and launch (prompt 11)
- [ ] MkDocs Material site on GitHub Pages, config reference generated from the models
- [ ] README: problem, 5-minute quick start, demo GIF, architecture diagram, comparison with alternatives
- [ ] v0.1.0 released

## Later
- [ ] MySQL/MariaDB · [ ] restic source · [ ] pgBackRest / WAL-G · [ ] Kubernetes Job engine
