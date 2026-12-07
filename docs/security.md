# Security model

restorecheck handles copies of production data, so its design starts from what it must never do.

## What it never does

- **Write to a backup source.** Sources only list and read: for S3, `ListObjectsV2` and `GetObject`; for a
  directory, `readdir` and `open` for reading. Read-only credentials are enough and recommended.
- **Restore into a database it did not create.** The `docker` engine creates its own container for every run.
  The `external` engine refuses a database that holds any object unless `allow_non_empty: true`, never
  touches `template0` or `template1`, and with `recreate_database` never drops `postgres`.
- **Publish a port.** The throwaway database is reachable only by restorecheck: inside its network
  namespace on `127.0.0.1` when restorecheck runs in a container, on a private bridge network of the run on a
  Linux host, or on the pod's loopback in Kubernetes.
- **Log, report or send secrets or data.** Passwords, tokens, keys and URLs with credentials are redacted
  in logs and error messages. Restore errors drop the `DETAIL`, `CONTEXT` and `Command was:` lines of
  PostgreSQL, which repeat row values, and mask quoted values; freshness checks report an age, never a
  value.

## What it leaves behind

Nothing that holds data:

- downloads go to a private directory (mode `0700`, files `0600`) that is removed after the run, also after
  an error or Ctrl+C;
- throwaway containers, networks and volumes carry the labels `restorecheck.managed=true` and the run id and
  are removed in every case; what a killed process leaves behind, `restorecheck cleanup` (and `serve` on
  start) removes;
- the `external` engine with `recreate_database` drops the restored database after the run.

## What it needs

| Access | Why | Keep it small |
|---|---|---|
| Read on the backups | finding and downloading the newest backup | a read-only S3 key for the prefix |
| The Docker API (`docker` engine) | starting the throwaway PostgreSQL | **root-equivalent on the host**: run restorecheck on a host or VM meant for it, or use Kubernetes with the `external` engine |
| A PostgreSQL user that can create databases (`external` engine) | restoring and, with `recreate_database`, dropping its database | a server that exists only for verification, such as the chart's sidecar |
| Outbound HTTPS | notifications, the Pushgateway | |

The throwaway container runs with memory, CPU and process limits, `no-new-privileges` and all capabilities
dropped except the five its entrypoint needs; its password is random for every run. The image runs as UID
10001 with a read-only root filesystem; the Helm chart adds the `RuntimeDefault` seccomp profile, drops all
capabilities and mounts no service account token.

## The supply chain

Release images are signed with cosign by the release workflow, without long-lived keys, and carry their
build provenance and an SPDX SBOM as attestations; the release fails when Trivy finds a HIGH or CRITICAL
vulnerability that has a fix. The PyPI package is published with trusted publishing. How to check a
release: [releasing](releasing.md#verifying-a-release).

## Reporting a vulnerability

Use GitHub's private vulnerability reporting: see
[SECURITY.md](https://github.com/r671h/restorecheck/blob/main/SECURITY.md).
