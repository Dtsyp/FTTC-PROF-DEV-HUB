#!/usr/bin/env bash
# Preparation of an Ubuntu 24.04 VM. Copy it together with deploy/server/fttc-deploy and run:
#   sudo bash bootstrap.sh <deploy-user> <domain>
# Installs Docker Engine from the official repository and git, opens only SSH/HTTP/HTTPS, installs
# the release script to /usr/local/lib/fttc, creates the prod stand in /opt/fttc and the dev stand
# in /opt/fttc-dev with random-password .env files, and a nightly prod database backup. Prod answers
# on <domain>, dev on dev.<domain>; both need HTTPS, so without a domain of your own use
# <ip-with-dashes>.sslip.io. A repeated run keeps .env files and updates the release script.
set -euo pipefail

usage="usage: sudo bash bootstrap.sh <deploy-user> <domain>"
deploy_user=${1:?$usage}
domain=${2:?$usage}
root=/opt/fttc

if [[ $EUID -ne 0 ]]; then
  echo "Run as root (sudo)" >&2
  exit 1
fi
here=$(dirname "$0")
release_script=$here/fttc-deploy
[[ -f $release_script ]] || release_script=$here/server/fttc-deploy
[[ -f $release_script ]] || { echo "fttc-deploy not found next to bootstrap.sh" >&2; exit 1; }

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
command -v git >/dev/null || { apt-get update; apt-get install -y git; }

# Root owns the release script, so a deployed revision cannot change how the next one is checked.
install -d -m 0755 /usr/local/lib/fttc
install -o root -g root -m 0755 "$release_script" /usr/local/lib/fttc/fttc-deploy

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

# Writes <dir>/.env once; a repeated run keeps existing passwords and addresses.
stand_env() {
  local dir=$1 stand=$2 address=$3 extra=$4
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
FTTC_TLS_DIR=$dir/tls
$extra
EOF
  chown "$deploy_user:$deploy_user" "$dir/.env"
  chmod 0600 "$dir/.env"
  echo "Created $dir/.env with random passwords"
}
stand_env "$root" prod "$domain" "FTTC_DEV_SITE_ADDRESS=dev.$domain"
stand_env /opt/fttc-dev dev "dev.$domain" ""
install -d -o "$deploy_user" -g "$deploy_user" -m 0750 "$root/backups"

# src links to the last release that passed its checks, so the backup never runs a failed one.
cat > /etc/cron.d/fttc-backup <<EOF
# Nightly PostgreSQL dump; keeps 14 days in $root/backups (copies off the VM are still to be agreed with ITMO).
30 3 * * * $deploy_user bash $root/src/deploy/backup.sh >> $root/backups/backup.log 2>&1
EOF

echo "Done. Log out and back in as $deploy_user so the docker group applies, then run 'bash deploy/deploy.sh prod <user@host> main' from your machine."
