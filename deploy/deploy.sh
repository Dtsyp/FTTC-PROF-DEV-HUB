#!/usr/bin/env bash
# Ship a committed revision to a stand on the VM and restart it. Run from the repository root:
#   bash deploy/deploy.sh <prod|dev> <user@host> [git-ref]
# GitHub Actions runs it from .github/workflows/deploy.yml: dev for pull requests, prod from main.
# Only committed files are sent (git archive); .env files and volumes stay on the server.
set -euo pipefail

usage="usage: bash deploy/deploy.sh <prod|dev> <user@host> [git-ref]"
stand=${1:?$usage}
target=${2:?$usage}
ref=${3:-HEAD}
case $stand in
  prod) root=/opt/fttc ;;
  dev) root=/opt/fttc-dev ;;
  *) echo "$usage" >&2; exit 2 ;;
esac
sha=$(git rev-parse --verify "$ref^{commit}")

echo "Deploying $sha to $stand on $target"
git archive --format=tar "$sha" | ssh "$target" "set -e
  rm -rf $root/src.new && mkdir -p $root/src.new
  tar -x -C $root/src.new
  bash $root/src.new/deploy/release.sh $stand $sha"
echo "Deployed $sha to $stand"
