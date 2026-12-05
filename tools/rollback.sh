#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ ${1:-} == --confirm-data-loss ]] || { echo 'Rolls back code AND data to before update; later votes may be lost. Use --confirm-data-loss'; exit 1; }
exec 9>data/deployment.lock
flock -n 9
mapfile -t previous < data/last-deployment
[[ ${previous[0]} =~ ^[0-9a-f]{40}$ && ${previous[1]} == data/backups/before-update/* ]]
[[ -z $(git status --porcelain --untracked-files=no) ]]
if [[ $(id -u) == 0 ]]; then dc=(docker compose); else dc=(sudo docker compose); fi
"${dc[@]}" stop
git checkout --detach "${previous[0]}"
python3 tools/restore.py "${previous[1]}"
if [[ -f data/last-deployment-drain.json && -f tools/deployment.py ]]; then
    cp -p data/last-deployment-drain.json data/deployment-drain.json
    python3 tools/deployment.py release
fi
"${dc[@]}" up -d --build
