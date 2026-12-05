#!/bin/bash
# Prebuild in a separate worktree/project while the current image keeps serving.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
exec 9>data/deployment.lock
flock -n 9
if [[ $(id -u) == 0 ]]; then dc=(docker compose); d=(docker); else dc=(sudo docker compose); d=(sudo docker); fi
[[ -z $(git status --porcelain --untracked-files=no) ]] || { echo 'Commit or discard tracked edits first'; exit 1; }
old=$(git rev-parse HEAD)
git fetch origin
branch=$(git symbolic-ref --short HEAD)
new=$(git rev-parse "origin/$branch")
git merge-base --is-ancestor "$old" "$new"
[[ $old != "$new" ]] || { echo 'Already current'; exit 0; }
project=$("${dc[@]}" config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')
staging="shiritori-build-${new:0:12}"
stage=$(mktemp -d)
cleanup() { for service in shiritori dictionary-updater backup; do "${d[@]}" image rm "$staging-$service" >/dev/null 2>&1 || true; done; git worktree remove --force "$stage" >/dev/null 2>&1 || true; rmdir "$stage" 2>/dev/null || true; }
trap cleanup EXIT
git worktree add --detach "$stage" "$new"
sc=("${dc[@]}" --project-name "$staging" --env-file "$root/.env" -f "$stage/compose.yaml")
"${sc[@]}" config --quiet
"${sc[@]}" build --pull --no-cache
"${sc[@]}" pull edge
# Don't allow staged images to replace running tags until traffic is stopped.
python3 tools/deployment.py begin
if [[ $(python3 tools/retention.py --get UPDATE_GRACEFUL) == 1 ]]; then
    if ! python3 tools/deployment.py drain --wait "$(python3 tools/retention.py --get UPDATE_MAX_WAIT_SECONDS)"; then
        python3 tools/deployment.py release
        python3 tools/deployment.py end
        exit 1
    fi
fi
if ! "${dc[@]}" stop; then
    echo 'Stop failed; inspect services and deployment-drain.json' >&2; exit 1
fi
snapshot=$(python3 tools/backup.py --output data/backups/before-update | tail -1) || {
    python3 tools/deployment.py release; "${dc[@]}" up -d --no-build; python3 tools/deployment.py end; exit 1;
}
[[ $snapshot == data/backups/before-update/* && -f $snapshot/state.sqlite3 ]] || { echo 'Snapshot missing; stopped for safety'; exit 1; }
printf '%s\n%s\n' "$old" "$snapshot" > data/last-deployment
if [[ -f data/deployment-drain.json ]]; then
    cp -p data/deployment-drain.json data/last-deployment-drain.json
else
    rm -f data/last-deployment-drain.json
fi
rollback() {
    echo 'Update failed; attempting rollback' >&2
    "${dc[@]}" stop || return 1
    git checkout --detach "$old" || return 1
    python3 tools/restore.py "$snapshot" || return 1
    python3 tools/deployment.py release || return 1
    "${dc[@]}" up -d --build || return 1
    python3 tools/deployment.py end
    echo "Rolled back to $old (detached HEAD; inspect before rejoining $branch)" >&2
}
activate_images() {
    for service in shiritori dictionary-updater backup; do
        "${d[@]}" image tag "$staging-$service" "$project-$service" || return 1
    done
}
if git merge --ff-only "$new" && activate_images && "${dc[@]}" config --quiet && "${dc[@]}" up -d --no-build --wait --wait-timeout 90 shiritori; then
    if ! "${dc[@]}" up -d --no-build --wait --wait-timeout 90; then
        echo 'New version may have accepted votes; inspect, do not restore automatically' >&2; exit 1
    fi
    python3 tools/deployment.py release
    python3 tools/deployment.py end
    python3 tools/retention.py || echo "Retention skipped; retry manually after checking backups" >&2
else
    rollback || echo 'Automatic rollback failed; leave stopped and inspect data/last-deployment' >&2
    exit 1
fi
