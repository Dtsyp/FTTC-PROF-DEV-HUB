#!/usr/bin/env bash
# Dump the database to /opt/fttc/backups and delete dumps older than 14 days.
# Runs nightly from /etc/cron.d/fttc-backup; can also be started by hand on the server.
set -euo pipefail
# Dumps contain personal data: readable only by the deploy user.
umask 077

root=/opt/fttc
out=$root/backups/fttc-$(date -u +%Y%m%dT%H%M%SZ).dump

cd "$root"
docker compose --env-file .env -f src/deploy/compose.yaml exec -T db \
  sh -ec 'PGPASSWORD="$POSTGRES_PASSWORD" pg_dump -h 127.0.0.1 -U postgres -Fc "$POSTGRES_DB"' > "$out.part"
mv "$out.part" "$out"
find "$root/backups" -name 'fttc-*.dump' -mtime +14 -delete
echo "$(date -u +%FT%TZ) saved $out ($(du -h "$out" | cut -f1))"
