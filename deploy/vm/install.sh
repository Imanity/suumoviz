#!/bin/sh
set -eu

# Run as root with a trusted archive created from this checkout. Never edits the
# existing project checkout, GitHub workflows, or other Nginx virtual hosts.
archive=$(realpath "$1")
release="/opt/suumoviz/releases/$(date -u +%Y%m%dT%H%M%SZ)"
test -f "$archive"
id suumoviz >/dev/null 2>&1 || useradd --system --home-dir /var/lib/suumoviz --shell /usr/sbin/nologin suumoviz
install -d -m 755 /opt/suumoviz/releases
install -d -m 750 -o suumoviz -g suumoviz /var/lib/suumoviz
mkdir "$release"
tar -xzf "$archive" -C "$release"
test -f "$release/web/dist-vm/index.html"
test -f "$release/src/suumoviz/vm/__main__.py"
if [ ! -f /var/lib/suumoviz/suumoviz.sqlite ]; then
    install -m 640 -o suumoviz -g suumoviz "$release/seed.sqlite" /var/lib/suumoviz/suumoviz.sqlite
fi
rm -f -- "$release/seed.sqlite"
python3 -m venv /opt/suumoviz/venv
/opt/suumoviz/venv/bin/python -m pip install --disable-pip-version-check --no-cache-dir 'lxml==6.2.1'
ln -sfn "$release" /opt/suumoviz/current
chmod -R a+rX "$release"
install -m 644 "$release"/deploy/vm/*.service "$release"/deploy/vm/*.timer /etc/systemd/system/
install -m 644 "$release/deploy/vm/nginx.conf" /etc/nginx/conf.d/suumoviz-vm.conf
nginx -t
systemctl daemon-reload
systemctl enable --now suumoviz-api.service
systemctl restart suumoviz-api.service
systemctl enable --now suumoviz-crawl.timer suumoviz-tokyo-sync.timer suumoviz-backup.timer
systemctl reload nginx
printf '%s\n' "Installed $release; API 127.0.0.1:8766, public page :8080"
