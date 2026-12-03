#!/bin/sh
# The demo's backup job: a custom-format pg_dump every BACKUP_INTERVAL seconds into /backups,
# keeping the newest BACKUP_KEEP dumps. Each dump is written under a temporary name and renamed
# once complete, so restorecheck never picks up a half-written file.
set -eu

interval="${BACKUP_INTERVAL:-60}"
keep="${BACKUP_KEEP:-5}"

while true; do
  name="shop-$(date -u +%Y%m%dT%H%M%SZ).dump"
  partial="/backups/.${name}.partial"
  if pg_dump --format=custom --file="${partial}" && mv "${partial}" "/backups/${name}"; then
    echo "backup written: ${name}"
  else
    echo "backup failed" >&2
    rm -f "${partial}"
  fi
  ls -1t /backups/shop-*.dump 2>/dev/null | tail -n +"$((keep + 1))" | xargs -r rm -f --
  sleep "${interval}"
done
