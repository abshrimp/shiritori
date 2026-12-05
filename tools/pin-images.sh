#!/bin/bash
# Print verified multi-platform index references; review and put into .env manually.
set -euo pipefail
for spec in 'PYTHON_IMAGE python:3.12-slim' 'NGINX_IMAGE nginx:stable-alpine'; do
    read -r name image <<< "$spec"
    # Resolve once, then verify the immutable index, not the mutable tag.
    digest=$(docker buildx imagetools inspect "$image" --format '{{json .Manifest}}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["digest"])')
    [[ $digest =~ ^sha256:[a-f0-9]{64}$ ]]
    docker buildx imagetools inspect "$image@$digest" --raw | python3 -c 'import json,sys; x=json.load(sys.stdin); p={(m.get("platform",{}).get("os"),m.get("platform",{}).get("architecture")) for m in x["manifests"]}; assert {("linux","amd64"),("linux","arm64")} <= p'
    printf '%s=%s@%s\n' "$name" "$image" "$digest"
done
