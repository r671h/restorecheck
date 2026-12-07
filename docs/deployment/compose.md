# Docker Compose

`restorecheck serve` is a small daemon: it verifies each target on its cron `schedule` and serves
`/metrics`, `/healthz` and `/readyz` on port 9187. In a container it needs the Docker socket to start the
throwaway databases, which join its network namespace and are reachable from nothing else.

```yaml
services:
  restorecheck:
    image: ghcr.io/r671h/restorecheck:latest
    read_only: true
    tmpfs:
      - /tmp                       # downloads; use a volume for backups larger than your memory
    group_add:
      - "${DOCKER_GID:-0}"         # the group of the socket: stat -c %g /var/run/docker.sock
    environment:
      TZ: Europe/Berlin            # the time zone of the schedules
      AWS_ACCESS_KEY_ID: ${AWS_ACCESS_KEY_ID}
      AWS_SECRET_ACCESS_KEY: ${AWS_SECRET_ACCESS_KEY}
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - ./restorecheck.yaml:/etc/restorecheck/restorecheck.yaml:ro
      - restorecheck-state:/var/lib/restorecheck
    ports:
      - "127.0.0.1:9187:9187"
    stop_grace_period: 6m          # longer than serve.shutdown_grace (5m)
    restart: unless-stopped

volumes:
  restorecheck-state:
```

- `SIGHUP` (`docker compose kill -s HUP restorecheck`) reloads the configuration; an invalid file keeps the
  previous one and sets `restorecheck_config_reload_success` to 0.
- `docker compose stop` lets running restores finish within `serve.shutdown_grace` before it exits.
- `/readyz` answers 503 while Docker does not, so a health check or a load balancer notices.

The [demo](https://github.com/r671h/restorecheck/tree/main/examples/compose) adds a database, a backup job,
Prometheus, Alertmanager and Grafana with the dashboard, and a script that breaks a backup to show the alert.
