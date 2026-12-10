#!/bin/bash
# Run as imanity14, directly or through Remote Dashboard. Builds only the VM app.
set -Eeuo pipefail

REF=${1:-main}
if [ "$#" -gt 1 ] || [ "${#REF}" -gt 128 ] || [[ ! "$REF" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || [[ "$REF" == *..* || "$REF" == *//* || "$REF" == */ ]]; then
    echo 'Use a branch, tag or full commit SHA (default: main).' >&2
    exit 2
fi
ROOT=/home/imanity14/apps/suumoviz
SOURCE="$ROOT/build"
REPOSITORY=https://github.com/Imanity/suumoviz.git
mkdir -p "$ROOT"
exec 9>"$ROOT/deploy.lock"
flock -w 30 9 || { echo 'Another SuumoViz deployment is running.' >&2; exit 1; }
python3 -c 'import shutil; assert shutil.disk_usage("/").free >= 768*1024**2, "Need at least 768 MiB free before building"'
if [ ! -d "$SOURCE/.git" ]; then
    git init -q "$SOURCE"
    git -C "$SOURCE" remote add origin "$REPOSITORY"
fi
test "$(git -C "$SOURCE" remote get-url origin)" = "$REPOSITORY"
git -C "$SOURCE" fetch --depth=1 --no-tags origin "$REF"
git -C "$SOURCE" checkout --force --detach FETCH_HEAD
cd "$SOURCE"
echo "Building VM release: $(git rev-parse HEAD)"
export NODE_OPTIONS=--max-old-space-size=320
lock_hash=$(sha256sum web/package-lock.json | cut -d' ' -f1)
installed_hash=$(cat "$ROOT/npm-lock.sha256" 2>/dev/null || true)
if [ ! -d web/node_modules ] || [ "$lock_hash" != "$installed_hash" ]; then
    rm -f -- "$ROOT/npm-lock.sha256"
    npm --prefix web ci --no-audit --no-fund
    printf '%s\n' "$lock_hash" > "$ROOT/npm-lock.sha256"
fi
npm --prefix web test
npm --prefix web run build:vm
python3 tools/package_vm.py --out "$ROOT/release.tar.gz"
# This is trusted, already-pushed project code; no developer checkout is changed.
sudo -n bash "$SOURCE/deploy/vm/install.sh" "$ROOT/release.tar.gz"
echo "Deployed $(git rev-parse HEAD) to http://35.189.153.229:8080/"
