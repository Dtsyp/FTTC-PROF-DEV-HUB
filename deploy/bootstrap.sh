#!/usr/bin/env bash
# One-time preparation of a clean Ubuntu 24.04 VM. Run on the server:
#   sudo bash bootstrap.sh <deploy-user> [domain]
# Installs Docker Engine from the official repository, opens only SSH/HTTP/HTTPS, creates the prod
# stand in /opt/fttc and the dev stand in /opt/fttc-dev with random-password .env files, and a
# nightly prod database backup. With a domain, prod answers on it and dev on dev.<domain>.
set -euo pipefail

usage="usage: sudo bash bootstrap.sh <deploy-user> [domain]"
deploy_user=${1:?$usage}
domain=${2:-}
root=/opt/fttc

if [[ $EUID -ne 0 ]]; then
  echo "Run as root (sudo)" >&2
  exit 1
fi

if ! command -v docker >/dev/null; then
  apt-get update
  apt-get install -y ca-certificates curl
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
elif ! docker compose version >/dev/null 2>&1 || ! docker buildx version >/dev/null 2>&1; then
  # Docker was preinstalled without the Compose/Buildx plugins.
  apt-get update
  apt-get install -y docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker
usermod -aG docker "$deploy_user"

# Docker publishes ports past ufw rules, so only 80/443 are published in compose.yaml.
# Without ufw the provider's network firewall is relied on.
if command -v ufw >/dev/null; then
  ufw allow OpenSSH
  ufw allow 80/tcp
  ufw allow 443/tcp
  ufw --force enable
else
  echo "ufw not installed: make sure the provider firewall allows 22, 80 and 443"
fi

if [[ -n $domain ]]; then
  prod_address=$domain dev_address=dev.$domain
else
  # Without a domain prod serves HTTP by IP and dev stays unpublished.
  prod_address=:80 dev_address=dev.localhost
fi

# Writes <dir>/.env once; a repeated run keeps existing passwords and addresses.
stand_env() {
  local dir=$1 stand=$2 mode=$3 address=$4 extra=$5
  install -d -o "$deploy_user" -g "$deploy_user" -m 0750 "$dir"
  [[ -f $dir/.env ]] && return
  secret() { openssl rand -hex 24; }
  cat > "$dir/.env" <<EOF
FTTC_STAND=$stand
FTTC_DB_NAME=fttc
FTTC_ADMIN_PASSWORD=$(secret)
FTTC_MIGRATOR_PASSWORD=$(secret)
FTTC_APP_PASSWORD=$(secret)
FTTC_SITE_ADDRESS=$address
FTTC_SITE_MODE=$mode
FTTC_DEMO_PASSWORD=$(secret)
$extra
EOF
  chown "$deploy_user:$deploy_user" "$dir/.env"
  chmod 0600 "$dir/.env"
  echo "Created $dir/.env with random passwords"
}
stand_env "$root" prod pilot "$prod_address" "FTTC_DEV_SITE_ADDRESS=$dev_address"
stand_env /opt/fttc-dev dev demo "$dev_address" ""
install -d -o "$deploy_user" -g "$deploy_user" -m 0750 "$root/backups"

cat > /etc/cron.d/fttc-backup <<EOF
# Nightly PostgreSQL dump; keeps 14 days in $root/backups (copies off the VM are still to be agreed with ITMO).
30 3 * * * $deploy_user bash $root/src/deploy/backup.sh >> $root/backups/backup.log 2>&1
EOF

echo "Done. Log out and back in as $deploy_user so the docker group applies, then run 'bash deploy/deploy.sh prod <user@host> main' from your machine."
