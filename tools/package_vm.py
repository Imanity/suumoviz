"""Package only the VM runtime and its separately built page; no GitHub write operations."""

import argparse
import io
import json
import subprocess
import tarfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--seed", type=Path, help="Closed, checkpointed SQLite DB for first installation"
    )
    args = parser.parse_args()
    if not (ROOT / "web/dist-vm/index.html").exists():
        parser.error("run npm --prefix web run build:vm first")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    manifest = json.dumps({"commit": commit, "created_at": datetime.now(UTC).isoformat()}).encode()
    with tarfile.open(args.out, "w:gz") as archive:
        for name in ("src", "deploy/vm", "pyproject.toml", "README.md", "web/dist-vm"):
            archive.add(
                ROOT / name,
                arcname=name,
                filter=lambda item: None if "__pycache__" in item.name else item,
            )
        if args.seed:
            if any(Path(str(args.seed) + suffix).exists() for suffix in ("-wal", "-shm")):
                parser.error("close all seed database connections and checkpoint WAL first")
            archive.add(args.seed, arcname="seed.sqlite")
        info = tarfile.TarInfo("release.json")
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))
    print(f"{args.out}: {args.out.stat().st_size:,} bytes, source {commit}")


if __name__ == "__main__":
    main()
