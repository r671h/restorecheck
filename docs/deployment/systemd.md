# systemd timer

On a Linux host with Docker Engine, restorecheck runs directly on the host: it starts the throwaway
PostgreSQL on a private bridge network of the run and reaches it at its container address.

1. Install restorecheck for all users:

    ```sh
    sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx install restorecheck
    ```

2. Create a user in the `docker` group (it starts containers through the Docker API, which is root-equivalent
   on the host; give it nothing else):

    ```sh
    sudo useradd --system --groups docker --shell /usr/sbin/nologin restorecheck
    ```

3. Put the configuration in `/etc/restorecheck/restorecheck.yaml` and the secrets it references as `${VAR}`
   in `/etc/restorecheck/env` (mode `0600`, owned by root):

    ```sh
    AWS_ACCESS_KEY_ID=...
    AWS_SECRET_ACCESS_KEY=...
    TELEGRAM_BOT_TOKEN=...
    ```

    Keep the state file and the report under `/var/lib/restorecheck`, which systemd creates for the unit:

    ```yaml
    state:
      path: /var/lib/restorecheck/state.json
    report:
      json_path: /var/lib/restorecheck/last-report.json
    metrics:
      textfile: /var/lib/node_exporter/textfile_collector/restorecheck.prom
    ```

4. Install the units from
   [`examples/systemd`](https://github.com/r671h/restorecheck/tree/main/examples/systemd) and start the timer:

    ```sh
    sudo cp restorecheck.service restorecheck.timer /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now restorecheck.timer
    sudo systemctl start restorecheck.service      # one run now
    journalctl -u restorecheck.service             # its log
    ```

The unit's exit status is restorecheck's exit code, so `systemctl status` and `OnFailure=` units see a bad
backup (1) and a verification that could not run (3) as failures. With `metrics.textfile`, node_exporter's
textfile collector exposes the results to Prometheus; with `state.path`, the time of the last success
survives between runs.
