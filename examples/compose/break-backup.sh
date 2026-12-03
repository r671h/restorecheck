#!/bin/sh
# Simulates a backup job that went wrong: stops the backup service and stores a truncated copy of
# the newest dump as the newest backup. The next verification fails and the alert fires.
set -eu
cd "$(dirname "$0")"
# Git Bash on Windows would otherwise rewrite the container paths below.
export MSYS_NO_PATHCONV=1

docker compose stop backup
docker compose run --rm --no-deps --entrypoint sh backup -c '
  newest=$(ls -1t /backups/shop-*.dump | head -n 1)
  size=$(wc -c < "$newest")
  broken="/backups/shop-$(date -u +%Y%m%dT%H%M%SZ)-truncated.dump"
  head -c "$((size / 2))" "$newest" > "$broken"
  echo "wrote $broken: the first $((size / 2)) of $size bytes of $newest"
'
echo "The next verification fails. Resume good backups with: docker compose start backup"
