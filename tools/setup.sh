#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
mkdir -p data
chmod 700 data
# Shared host deployment lock; never remove it while in use.
[ -e data/deployment.lock ] || touch data/deployment.lock
chmod 600 data/deployment.lock
if [ ! -f .env ]; then
    cp .env.example .env
    printf '\nAPP_UID=%s\nAPP_GID=%s\n' "$(id -u)" "$(id -g)" >> .env
fi
chmod 600 .env
if [ ! -f data/dictionary.sqlite3 ] || [ "$#" -gt 0 ]; then
    python3 tools/setup_dictionary.py "$@"
else
    printf '%s\n' 'Dictionary already exists; preserved.'
fi
printf '%s\n' 'Edit .env before starting docker compose.'
