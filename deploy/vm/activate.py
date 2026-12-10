"""Activate a prepared VM release; restore code, dependencies and config on failure."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path


class Deployment:
    def __init__(self, release: Path, root: Path = Path("/")):
        self.release = release.resolve()
        self.root = root
        self.current = root / "opt/suumoviz/current"
        self.previous = self.current.resolve() if self.current.is_symlink() else None
        self.database = root / "var/lib/suumoviz/suumoviz.sqlite"
        self.saved = {}
        self.switched = False
        self.units = [
            "suumoviz-api.service",
            "suumoviz-crawl.timer",
            "suumoviz-rent.timer",
            "suumoviz-backup.timer",
        ]
        # Units of earlier releases: stopped and removed, restored on rollback. The VM now
        # crawls Tokyo itself, so the copy of the Pages data branch must no longer be imported.
        self.retired_timers = ["suumoviz-tokyo-sync.timer"]
        self.retired_files = ["suumoviz-tokyo-sync.timer", "suumoviz-tokyo-sync.service"]
        self.unit_states = {}

    def command(self, *args, check=True):
        return subprocess.run(args, check=check)

    def write(self, target, content, mode=0o644):
        if target not in self.saved:
            self.saved[target] = (
                (target.read_bytes(), stat.S_IMODE(target.stat().st_mode))
                if target.exists()
                else None
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".suumoviz-next")
        temporary.write_bytes(content)
        temporary.chmod(mode)
        os.replace(temporary, target)

    def remove(self, target):
        if target.exists():
            self.write(target, target.read_bytes(), stat.S_IMODE(target.stat().st_mode))
            target.unlink()

    def switch(self, destination):
        temporary = self.current.with_name(".current-next")
        temporary.unlink(missing_ok=True)
        temporary.symlink_to(destination, target_is_directory=True)
        os.replace(temporary, self.current)

    def assets(self):
        public = self.release / "web/dist-vm"
        assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', (public / "index.html").read_text())
        if not assets:
            raise ValueError("Built index has no assets")
        for asset in assets:
            path = (public / asset.lstrip("/")).resolve()
            if not path.is_relative_to(public.resolve()) or not path.is_file():
                raise ValueError("Missing or invalid built asset")
        return assets

    def health(self, base, *, page=False):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        error = None
        for _ in range(30):
            try:
                with opener.open(base + "/api/meta", timeout=2) as response:
                    meta = json.load(response)
                if not meta.get("latest_date") or len(meta.get("prefectures", [])) != 4:
                    raise ValueError("Incomplete metadata")
                if page:
                    for path in ["/", *self.assets()]:
                        with opener.open(base + path, timeout=3) as response:
                            response.read()
                return
            except (OSError, ValueError) as exc:
                error = exc
                time.sleep(1)
        raise RuntimeError(f"Health check failed: {base}") from error

    def migrate(self):
        """Convert the database for this release. Earlier tables are kept, so the previous
        release still runs on it after a rollback."""
        if not self.database.exists():
            return
        self.command(
            "/usr/sbin/runuser",
            "-u",
            "suumoviz",
            "--",
            "/usr/bin/env",
            f"PYTHONPATH={self.release / 'src'}",
            str(self.release / ".venv/bin/python"),
            "-m",
            "suumoviz.vm",
            "--db",
            str(self.database),
            "migrate",
        )

    def preflight(self):
        if self.current.exists() and not self.current.is_symlink():
            raise ValueError("current must be a symlink")
        manifest = json.loads((self.release / "release.json").read_text())
        if not re.fullmatch(r"[0-9a-f]{40}", manifest["commit"]):
            raise ValueError("Invalid release commit")
        self.assets()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        process = subprocess.Popen(
            [
                "/usr/sbin/runuser",
                "-u",
                "suumoviz",
                "--",
                "/usr/bin/env",
                f"PYTHONPATH={self.release / 'src'}",
                str(self.release / ".venv/bin/python"),
                "-m",
                "suumoviz.vm",
                "--db",
                str(self.database),
                "serve",
                "--port",
                str(port),
            ],
            start_new_session=True,
        )
        try:
            self.health(f"http://127.0.0.1:{port}")
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)

    @contextmanager
    def writer_lock(self):
        # Wait for an existing writer; never restart or kill a running crawl.
        with (self.database.parent / "writer.lock").open("a") as lock:
            deadline = time.monotonic() + 600
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Existing database writer is still running") from None
                    time.sleep(1)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def dashboard(self):
        config = self.root / "etc/remote-dashboard/projects.json"
        helper = self.root / "usr/local/libexec/remote-dashboard-helper"
        if not config.exists() or not helper.is_file():
            return
        payload = json.loads(config.read_text())
        entry = json.loads((self.release / "deploy/vm/dashboard-project.json").read_text())
        payload["projects"] = [p for p in payload["projects"] if p["id"] != entry["id"]] + [entry]
        self.write(config, (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode())
        self.command(str(helper), "validate")

    def activate(self):
        source = self.release / "deploy/vm"
        for unit in [*self.units, *self.retired_timers]:
            self.unit_states[unit] = {
                op: self.command("systemctl", op, "--quiet", unit, check=False).returncode == 0
                for op in ("is-active", "is-enabled")
            }
        for unit in [*source.glob("*.service"), *source.glob("*.timer")]:
            self.write(self.root / "etc/systemd/system" / unit.name, unit.read_bytes())
        self.write(
            self.root / "etc/nginx/conf.d/suumoviz-vm.conf", (source / "nginx.conf").read_bytes()
        )
        self.write(
            self.root / "usr/local/bin/suumoviz-deploy", (source / "deploy.sh").read_bytes(), 0o755
        )
        self.command("nginx", "-t")
        # The writer lock is held, so a retired job cannot be running at this point.
        for unit in self.retired_timers:
            if (self.root / "etc/systemd/system" / unit).exists():
                self.command("systemctl", "disable", "--now", unit, check=False)
        for name in self.retired_files:
            self.remove(self.root / "etc/systemd/system" / name)
        self.switch(self.release)
        self.switched = True
        self.command("systemctl", "daemon-reload")
        self.command("systemctl", "enable", "suumoviz-api.service")
        self.command("systemctl", "restart", "suumoviz-api.service")
        self.command("systemctl", "reload", "nginx")
        self.health("http://127.0.0.1:8080", page=True)
        self.dashboard()
        self.command("systemctl", "enable", "--now", *self.units[1:])

    def rollback(self):
        for unit, state in self.unit_states.items():
            if unit in self.retired_timers:
                continue
            if not state["is-active"]:
                self.command("systemctl", "stop", unit)
            if not state["is-enabled"]:
                self.command("systemctl", "disable", unit)
        if self.switched:
            if self.previous:
                self.switch(self.previous)
            else:
                self.current.unlink(missing_ok=True)
        for target, saved in self.saved.items():
            if saved is None:
                target.unlink(missing_ok=True)
            else:
                self.write(target, *saved)
        self.command("systemctl", "daemon-reload")
        for unit in self.retired_timers:
            state = self.unit_states.get(unit, {})
            if state.get("is-enabled"):
                self.command("systemctl", "enable", unit)
            if state.get("is-active"):
                self.command("systemctl", "start", unit)
        self.command("nginx", "-t")
        self.command("systemctl", "reload", "nginx")
        if self.switched and self.previous:
            self.command("systemctl", "restart", "suumoviz-api.service")
            self.health("http://127.0.0.1:8080")
        print("Restored previous code, Python environment and service configuration.", flush=True)

    def prune(self):
        releases = self.current.parent / "releases"
        keep = {self.release, self.previous}
        for path in releases.iterdir():
            if (
                re.fullmatch(r"[0-9]{8}T[0-9]{6,15}Z", path.name)
                and not path.is_symlink()
                and path.is_dir()
                and path.resolve().parent == releases.resolve()
                and path.resolve() not in keep
            ):
                shutil.rmtree(path)

    def run(self):
        with self.writer_lock():
            self.migrate()
            self.preflight()
            try:
                self.activate()
            except Exception:
                print("Activation failed; restoring previous release.", flush=True)
                self.rollback()
                raise
        try:
            self.prune()
        except OSError as exc:
            print(f"Release is healthy; old release cleanup failed: {exc}", flush=True)
        print(f"Healthy release: {self.release}", flush=True)


if __name__ == "__main__":
    Deployment(Path(sys.argv[1])).run()
