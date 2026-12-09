import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

root = Path("/var/lib/suumoviz")
source = root / "suumoviz.sqlite"
backups = root / "backups"
backups.mkdir(exist_ok=True)
if shutil.disk_usage(root).free < source.stat().st_size * 2 + 200 * 1024**2:
    raise SystemExit("Not enough free disk for a consistent backup; expand the data disk.")
name = datetime.now(UTC).strftime("suumoviz-%Y%m%d.sqlite")
target = backups / name
temporary = target.with_suffix(".tmp")
with (
    closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as con,
    closing(sqlite3.connect(temporary)) as dest,
):
    con.backup(dest, pages=128, sleep=0.05)
temporary.replace(target)
for old in sorted(backups.glob("suumoviz-*.sqlite"))[:-2]:
    if old.resolve().parent == backups.resolve():
        old.unlink()
print(f"Created {target.name}; retained the latest two daily backups")
