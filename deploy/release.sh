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
c="docker compose -p $project --env-file .env -f src/deploy/compose.yaml"

# The app connects to PostgreSQL with verify-full TLS, so each stand keeps its own CA and a
# certificate for the host name "db". Issued once; tls/ stays outside src and survives releases.
if [[ ! -f tls/db.crt ]]; then
  (umask 077 && mkdir -p tls && cd tls
   openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 \
     -subj "/CN=fttc-$stand-db-ca" -keyout ca.key -out ca.crt 2>/dev/null
   openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
     -subj "/CN=db" -keyout db.key -out db.csr 2>/dev/null
   printf 'subjectAltName=DNS:db\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n' > db.ext
   openssl x509 -req -in db.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 3650 \
     -extfile db.ext -out db.crt 2>/dev/null
   rm db.csr db.ext
   # The app user reads ca.crt; db reads the keys as root before handing them to postgres.
   chmod 0644 ca.crt db.crt)
fi

docker network inspect fttc-edge >/dev/null 2>&1 || docker network create fttc-edge >/dev/null
if [[ $stand == dev ]]; then
  $c down -v --remove-orphans
fi
# --remove-orphans also drops the proxy that used to live in the prod stack.
$c up -d --build --wait --remove-orphans
$c exec -T app python deploy/healthcheck.py

if [[ $stand == prod ]]; then
  docker volume create fttc_caddy_data >/dev/null
  docker volume create fttc_caddy_config >/dev/null
  # The Caddyfile bind mount still points to the previous checkout until the proxy is recreated.
  docker compose -p fttc-edge --env-file .env -f src/deploy/edge/compose.yaml up -d --wait --force-recreate
fi
docker image prune -f >/dev/null
