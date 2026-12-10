"""Exercise release switching and rollback without touching system services."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fcntl", reason="VM activation uses Linux flock and symlinks")
SCRIPT = Path(__file__).resolve().parents[1] / "deploy/vm/activate.py"
RETIRED = ("suumoviz-tokyo-sync.service", "suumoviz-tokyo-sync.timer")
spec = importlib.util.spec_from_file_location("vm_activate", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SandboxDeployment(module.Deployment):
    fail_preflight = False
    fail_nginx = False
    fail_health = False
    fail_dashboard = False

    def __init__(self, *args):
        super().__init__(*args)
        self.commands = []

    def command(self, *args, check=True):
        self.commands.append(args)
        if args == ("nginx", "-t") and self.fail_nginx:
            self.fail_nginx = False
            raise RuntimeError("Invalid nginx configuration")
        if args[-1] == "validate" and self.fail_dashboard:
            raise RuntimeError("Invalid dashboard configuration")
        return SimpleNamespace(returncode=0)

    def preflight(self):
        if self.fail_preflight:
            raise RuntimeError("Candidate API failed")
        self.assets()

    def health(self, base, *, page=False):
        if page and self.fail_health:
            raise RuntimeError("New API unhealthy")


@pytest.fixture
def deployment(tmp_path):
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    old = tmp_path / "opt/suumoviz/releases/20261209T100000Z"
    new = tmp_path / "opt/suumoviz/releases/20261209T110000Z"
    write(old / ".venv/marker", "old dependencies")
    (tmp_path / "opt/suumoviz/current").symlink_to(old, target_is_directory=True)
    write(new / "web/dist-vm/index.html", '<script src="/assets/app.js"></script>')
    write(new / "web/dist-vm/assets/app.js", "new frontend")
    source = new / "deploy/vm"
    for unit in (
        "suumoviz-api.service",
        "suumoviz-crawl.service",
        "suumoviz-crawl.timer",
        "suumoviz-rent.service",
        "suumoviz-rent.timer",
        "suumoviz-backup.service",
        "suumoviz-backup.timer",
    ):
        write(source / unit, "new unit")
        write(tmp_path / "etc/systemd/system" / unit, "old unit")
    # Installed by an earlier release, no longer shipped.
    for unit in RETIRED:
        write(tmp_path / "etc/systemd/system" / unit, "old unit")
    write(source / "nginx.conf", "new nginx")
    write(source / "deploy.sh", "new deployment wrapper")
    write(source / "dashboard-project.json", json.dumps({"id": "suumoviz", "actions": ["deploy"]}))
    write(tmp_path / "usr/local/bin/suumoviz-deploy", "old deployment wrapper")
    write(tmp_path / "usr/local/libexec/remote-dashboard-helper", "sandbox helper")
    write(tmp_path / "etc/nginx/conf.d/suumoviz-vm.conf", "old nginx")
    write(
        tmp_path / "etc/remote-dashboard/projects.json",
        json.dumps(
            {
                "projects": [
                    {"id": "dashboard", "actions": ["restart"]},
                    {"id": "suumoviz", "actions": []},
                ]
            }
        ),
    )
    write(tmp_path / "var/lib/suumoviz/suumoviz.sqlite", "persistent database")
    return SandboxDeployment(new, tmp_path)


def migration(d):
    return d.commands[0][-1] == "migrate" and str(d.release / ".venv/bin/python") in d.commands[0]


def test_successful_activation_preserves_data_and_other_projects(deployment):
    d = deployment
    d.run()
    # The database is converted by the new release before its API is checked.
    assert migration(d)
    assert d.commands[0][:3] == ("/usr/sbin/runuser", "-u", "suumoviz")
    assert d.current.resolve() == d.release
    assert d.database.read_text() == "persistent database"
    assert d.previous.is_dir()
    projects = json.loads((d.root / "etc/remote-dashboard/projects.json").read_text())["projects"]
    assert projects == [
        {"id": "dashboard", "actions": ["restart"]},
        {"id": "suumoviz", "actions": ["deploy"]},
    ]
    assert d.commands.count(("systemctl", "restart", "suumoviz-api.service")) == 1
    assert ("systemctl", "restart", "suumoviz-crawl.service") not in d.commands
    assert ("systemctl", "disable", "--now", "suumoviz-tokyo-sync.timer") in d.commands
    assert all(not (d.root / "etc/systemd/system" / unit).exists() for unit in RETIRED)
    assert d.commands[-1] == (
        "systemctl",
        "enable",
        "--now",
        "suumoviz-crawl.timer",
        "suumoviz-rent.timer",
        "suumoviz-backup.timer",
    )


def test_unhealthy_release_restores_code_dependencies_and_configuration(deployment):
    d = deployment
    d.fail_health = True
    with pytest.raises(RuntimeError, match="unhealthy"):
        d.run()
    assert d.current.resolve() == d.previous
    assert (d.current / ".venv/marker").read_text() == "old dependencies"
    assert d.database.read_text() == "persistent database"
    assert (d.root / "etc/systemd/system/suumoviz-api.service").read_text() == "old unit"
    assert (d.root / "etc/nginx/conf.d/suumoviz-vm.conf").read_text() == "old nginx"
    assert (d.root / "usr/local/bin/suumoviz-deploy").read_text() == "old deployment wrapper"
    projects = json.loads((d.root / "etc/remote-dashboard/projects.json").read_text())["projects"]
    assert projects[-1]["actions"] == []
    assert d.commands.count(("systemctl", "restart", "suumoviz-api.service")) == 2
    # The retired synchronization comes back exactly as it was.
    assert all((d.root / "etc/systemd/system" / unit).read_text() == "old unit" for unit in RETIRED)
    assert ("systemctl", "enable", "suumoviz-tokyo-sync.timer") in d.commands
    assert ("systemctl", "stop", "suumoviz-tokyo-sync.service") not in d.commands


def test_invalid_nginx_config_is_restored_before_switch(deployment):
    d = deployment
    d.fail_nginx = True
    with pytest.raises(RuntimeError, match="nginx"):
        d.run()
    assert d.current.resolve() == d.previous
    assert (d.root / "etc/nginx/conf.d/suumoviz-vm.conf").read_text() == "old nginx"
    assert ("systemctl", "restart", "suumoviz-api.service") not in d.commands


def test_dashboard_failure_restores_previous_permissions_and_release(deployment):
    d = deployment
    d.fail_dashboard = True
    with pytest.raises(RuntimeError, match="dashboard"):
        d.run()
    assert d.current.resolve() == d.previous
    projects = json.loads((d.root / "etc/remote-dashboard/projects.json").read_text())["projects"]
    assert projects[-1]["actions"] == []
    assert (d.root / "usr/local/bin/suumoviz-deploy").read_text() == "old deployment wrapper"


def test_busy_writer_prevents_activation(deployment, monkeypatch):
    d = deployment

    def busy(*_):
        raise BlockingIOError

    ticks = iter([0, 601])
    monkeypatch.setattr(module.fcntl, "flock", busy)
    monkeypatch.setattr(module.time, "monotonic", lambda: next(ticks))
    with pytest.raises(TimeoutError, match="writer"):
        d.run()
    assert d.current.resolve() == d.previous
    assert d.saved == {}
    assert d.commands == []  # no conversion without the writer lock


def test_failed_candidate_does_not_modify_running_release(deployment):
    d = deployment
    d.fail_preflight = True
    with pytest.raises(RuntimeError, match="Candidate"):
        d.run()
    assert d.current.resolve() == d.previous
    # Only the conversion ran; it keeps the tables the running release reads.
    assert len(d.commands) == 1 and migration(d)
    assert d.saved == {}


def test_missing_assets_cannot_be_activated(deployment):
    d = deployment
    (d.release / "web/dist-vm/assets/app.js").unlink()
    with pytest.raises(ValueError, match="asset"):
        d.run()
    assert d.current.resolve() == d.previous
    assert len(d.commands) == 1 and migration(d)


def test_release_cleanup_keeps_rollback_and_ignores_other_paths(deployment):
    d = deployment
    unused = d.release.parent / "20261209T090000Z"
    unused.mkdir()
    unrelated = d.release.parent / "unrelated"
    unrelated.mkdir()
    link = d.release.parent / "20261209T080000Z"
    link.symlink_to(unrelated, target_is_directory=True)
    d.prune()
    assert not unused.exists()
    assert d.previous.is_dir() and d.release.is_dir()
    assert unrelated.is_dir() and link.is_symlink()


@pytest.mark.parametrize("ref", ["--help", "../main", "main;false", "main/", "a//b"])
def test_deploy_rejects_unsafe_refs_before_touching_the_vm(ref):
    result = subprocess.run(["bash", str(SCRIPT.with_name("deploy.sh")), ref], capture_output=True)
    assert result.returncode == 2
    assert b"Use a branch" in result.stderr
