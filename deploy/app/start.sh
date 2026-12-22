#!/bin/sh
# Container entry point: writes the production config for this stand and starts the cabinet.
# Only Caddy reaches port 8000 (Compose network), so listening on all interfaces is safe.
set -eu
: "${FTTC_PUBLIC_ORIGIN:?missing public origin}"
cat > /tmp/fttc.toml <<EOF
[server]
host = "0.0.0.0"
port = 8000

[auth]
mode = "production"
public_origin = "$FTTC_PUBLIC_ORIGIN"
EOF
exec python -m app /tmp/fttc.toml
