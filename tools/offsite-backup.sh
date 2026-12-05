#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
exec 8>data/deployment.lock
flock -n 8 || exit 1
: "${RESTIC_REPOSITORY:?Set RESTIC_REPOSITORY}"
: "${RESTIC_PASSWORD_FILE:?Set RESTIC_PASSWORD_FILE}"
docker compose exec -T shiritori python -c "from pathlib import Path; Path('data/backups/offsite').mkdir(mode=0o700,parents=True,exist_ok=True)"
exec 9>data/backups/offsite/.lock
flock -n 9 || exit 1
# Retry an existing verified snapshot first rather than creating unlimited copies.
set -- data/backups/offsite/????????T??????.??????Z
if [ -d "$1" ]; then snapshot=$1; else snapshot=$(docker compose exec -T shiritori python tools/backup.py --output data/backups/offsite); fi
case "$snapshot" in data/backups/offsite/*) ;; *) echo 'Unexpected snapshot path' >&2; exit 1;; esac
restic backup --compression auto --tag shiritori -- "$snapshot"
# Unique snapshot directory paths must not create independent retention groups.
restic forget --tag shiritori --group-by host,tags --keep-daily "${RESTIC_KEEP_DAILY:-7}" --keep-weekly "${RESTIC_KEEP_WEEKLY:-4}" --keep-monthly "${RESTIC_KEEP_MONTHLY:-6}"
if [ "${RESTIC_PRUNE:-0}" = 1 ]; then restic prune; fi
if [ "$(TZ=Asia/Tokyo date +%u)" = "${RESTIC_CHECK_WEEKDAY:-7}" ]; then restic check --read-data-subset=5%; fi
rm -rf -- "$snapshot"
