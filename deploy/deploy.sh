#!/usr/bin/env bash
# Ask the VM to release a pushed revision on a stand. Run from the repository root:
#   bash deploy/deploy.sh <prod|dev> <user@host> [git-ref]
# Nothing is uploaded: deploy/server/fttc-deploy on the VM fetches the revision from GitHub and
# decides whether the stand accepts it (prod: the tip of main or an earlier prod release, dev: the
# tip of a branch). GitHub Actions calls the VM the same way from .github/workflows/deploy.yml.
set -euo pipefail

usage="usage: bash deploy/deploy.sh <prod|dev> <user@host> [git-ref]"
stand=${1:?$usage}
target=${2:?$usage}
ref=${3:-HEAD}
case $stand in
  prod|dev) ;;
  *) echo "$usage" >&2; exit 2 ;;
esac
sha=$(git rev-parse --verify "$ref^{commit}")

# A deploy key is bound to its stand by a forced command and ignores the first two words;
# an operator key runs the installed script directly.
echo "Releasing $sha on $stand via $target"
ssh "$target" /usr/local/lib/fttc/fttc-deploy "$stand" release "$sha"
