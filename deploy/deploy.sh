#!/usr/bin/env bash
# Ship a committed revision to the VM and restart the stack. Run from the repository root:
#   bash deploy/deploy.sh <user@host> [git-ref]
# Only committed files are sent (git archive); /opt/fttc/.env and volumes stay on the server.
set -euo pipefail

target=${1:?usage: bash deploy/deploy.sh <user@host> [git-ref]}
ref=${2:-HEAD}
sha=$(git rev-parse --verify "$ref^{commit}")

echo "Deploying $sha to $target"
git archive --format=tar "$sha" | ssh "$target" "set -e
  rm -rf /opt/fttc/src.new && mkdir -p /opt/fttc/src.new
  tar -x -C /opt/fttc/src.new
  echo $sha > /opt/fttc/src.new/REVISION
  rm -rf /opt/fttc/src.old
  if [ -d /opt/fttc/src ]; then mv /opt/fttc/src /opt/fttc/src.old; fi
  mv /opt/fttc/src.new /opt/fttc/src
  cd /opt/fttc
  docker compose --env-file .env -f src/deploy/compose.yaml up -d --build --wait --remove-orphans
  # The Caddyfile bind mount still points to the previous checkout until the proxy is recreated.
  docker compose --env-file .env -f src/deploy/compose.yaml up -d --wait --no-deps --force-recreate proxy
  docker compose --env-file .env -f src/deploy/compose.yaml exec -T app \
    python -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/health').read().decode())\"
  docker image prune -f >/dev/null"
echo "Deployed $sha"
