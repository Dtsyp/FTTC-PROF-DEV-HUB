#!/usr/bin/env bash
# Runs on the VM from a freshly unpacked checkout: bash <root>/src.new/deploy/release.sh <prod|dev> <sha>
# Started by deploy.sh; makes src.new the stand's src, rebuilds the stand and waits for its healthcheck.
#   prod: /opt/fttc, keeps its databases, also recreates the shared proxy from deploy/edge.
#   dev:  /opt/fttc-dev, starts from empty databases every time, so pull requests with different
#         migrations can take turns on it.
set -euo pipefail

stand=${1:?usage: release.sh <prod|dev> <sha>}
sha=${2:?usage: release.sh <prod|dev> <sha>}
case $stand in
  prod) root=/opt/fttc project=fttc ;;
  dev) root=/opt/fttc-dev project=fttc-dev ;;
  *) echo "unknown stand: $stand" >&2; exit 2 ;;
esac

cd "$root"
echo "$sha" > src.new/REVISION
rm -rf src.old
if [[ -d src ]]; then mv src src.old; fi
mv src.new src

export FTTC_STAND=$stand
# The demo reports the released commit on /api/demo/version.
export FTTC_RELEASE_COMMIT=$sha
c="docker compose -p $project --env-file .env -f src/deploy/compose.yaml"

docker network inspect fttc-edge >/dev/null 2>&1 || docker network create fttc-edge >/dev/null
if [[ $stand == dev ]]; then
  $c down -v --remove-orphans
fi
# --remove-orphans also drops the proxy that used to live in the prod stack.
$c up -d --build --wait --remove-orphans
$c exec -T app python -m app.healthcheck

if [[ $stand == prod ]]; then
  docker volume create fttc_caddy_data >/dev/null
  docker volume create fttc_caddy_config >/dev/null
  # The Caddyfile bind mount still points to the previous checkout until the proxy is recreated.
  docker compose -p fttc-edge --env-file .env -f src/deploy/edge/compose.yaml up -d --wait --force-recreate
fi
docker image prune -f >/dev/null
