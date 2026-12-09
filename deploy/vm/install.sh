#!/bin/bash
# Trusted VM archive only. Build first, then validate and activate with rollback.
set -Eeuo pipefail
archive=$(realpath "$1")
test -f "$archive"
install -d -m 755 /opt/suumoviz/releases
exec 8>/run/lock/suumoviz-install.lock
flock -w 30 8
release="/opt/suumoviz/releases/$(date -u +%Y%m%dT%H%M%S%NZ)"
mkdir "$release"
cleanup_failed() {
    code=$?
    if [ "$code" -ne 0 ]; then
        python3 - "$release" <<'PY'
import shutil, sys
from pathlib import Path
path = Path(sys.argv[1]).resolve()
current = Path('/opt/suumoviz/current').resolve()
if path.parent == Path('/opt/suumoviz/releases') and path != current:
    shutil.rmtree(path)
PY
    fi
    exit "$code"
}
trap cleanup_failed EXIT
tar -xzf "$archive" -C "$release"
test -f "$release/web/dist-vm/index.html"
test -f "$release/src/suumoviz/vm/__main__.py"
id suumoviz >/dev/null 2>&1 || useradd --system --home-dir /var/lib/suumoviz --shell /usr/sbin/nologin suumoviz
install -d -m 750 -o suumoviz -g suumoviz /var/lib/suumoviz
touch /var/lib/suumoviz/writer.lock
chown suumoviz:suumoviz /var/lib/suumoviz/writer.lock
chmod 640 /var/lib/suumoviz/writer.lock
if [ ! -f /var/lib/suumoviz/suumoviz.sqlite ]; then
    install -m 640 -o suumoviz -g suumoviz "$release/seed.sqlite" /var/lib/suumoviz/suumoviz.sqlite
fi
rm -f -- "$release/seed.sqlite"
# Keep pip as an installer tool, outside runtime environments. Avoid rebuilding
# pip/setuptools for every release on the shared CPU of the e2-micro instance.
bootstrap=/opt/suumoviz/venv
test -x "$bootstrap/bin/pip" || python3 -m venv "$bootstrap"
python3 -m venv --without-pip "$release/.venv"
mapfile -t requirements < <(python3 - "$release/pyproject.toml" <<'PY'
import sys, tomllib
with open(sys.argv[1], 'rb') as source:
    for requirement in tomllib.load(source)['project']['dependencies']:
        print(requirement)
PY
)
test "${#requirements[@]}" -gt 0
"$bootstrap/bin/python" -m pip --python "$release/.venv/bin/python" install \
    --disable-pip-version-check --no-cache-dir --no-compile \
    --constraint "$release/deploy/vm/constraints.txt" "${requirements[@]}"
chmod -R a+rX "$release"
python3 "$release/deploy/vm/activate.py" "$release"
