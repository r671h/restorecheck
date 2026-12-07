# GitHub Actions

A scheduled workflow is enough to verify backups that live in S3: the runner is a Linux host with Docker
Engine, so restorecheck starts its throwaway PostgreSQL there and the job fails when a backup is bad.

```yaml
name: Verify backups

on:
  schedule:
    - cron: "0 6 * * *"
  workflow_dispatch:

permissions:
  contents: read

jobs:
  verify:
    runs-on: ubuntu-latest
    timeout-minutes: 60
    steps:
      - uses: actions/checkout@v7
      - uses: astral-sh/setup-uv@v10
      - name: Verify
        run: uvx restorecheck==0.1.0 run --config restorecheck.yaml --output json > report.json
        env:
          AWS_ACCESS_KEY_ID: ${{ secrets.BACKUP_READER_KEY_ID }}
          AWS_SECRET_ACCESS_KEY: ${{ secrets.BACKUP_READER_SECRET }}
      - name: Keep the report
        if: always()
        uses: actions/upload-artifact@v7
        with:
          name: restorecheck-report
          path: report.json
```

- Give the workflow read-only credentials for the backup bucket (`s3:ListBucket` and `s3:GetObject` on the
  prefix); restorecheck never writes to the source.
- Pin the actions by commit SHA and restorecheck by version, as above, so an update is a reviewed change.
- The data of a backup passes through the runner. For production data, prefer a self-hosted runner, or run
  restorecheck where the backups already are (systemd, Kubernetes).

The file is also in
[`examples/github-actions`](https://github.com/r671h/restorecheck/tree/main/examples/github-actions).
