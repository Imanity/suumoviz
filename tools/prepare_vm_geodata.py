"""Prepare the additional VM map data; never writes the GitHub Pages assets."""

from __future__ import annotations

import argparse
import urllib.request
import zipfile
from pathlib import Path

from make_boundaries import AreaIndex, add_estat_codes, full_chome, write_topology
from make_chome import convert


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mapshaper", required=True)
    parser.add_argument("--cache", type=Path, default=Path("tmp/vm-geodata"))
    args = parser.parse_args()
    args.mapshaper = str(Path(args.mapshaper).resolve())
    args.cache.mkdir(parents=True, exist_ok=True)
    for name, code in (("saitama", "11"), ("chiba", "12"), ("kanagawa", "14")):
        csv_path = Path(f"src/suumoviz/geodata/{name}_chome.csv")
        mlit = args.cache / f"{code}000-19.0b.zip"
        shp_zip = args.cache / f"estat-{code}.zip"
        for url, target in (
            (f"https://nlftp.mlit.go.jp/isj/dls/data/19.0b/{mlit.name}", mlit),
            (
                "https://www.e-stat.go.jp/gis/statmap-search/data?"
                f"dlserveyId=A002005212020&code={code}&coordSys=1&format=shape&"
                "downloadType=5&datum=2011",
                shp_zip,
            ),
        ):
            if not target.exists():
                urllib.request.urlretrieve(url, target)
        convert(mlit, csv_path)
        shp_dir = args.cache / code
        with zipfile.ZipFile(shp_zip) as archive:
            archive.extractall(shp_dir)
        shp = next(shp_dir.rglob("*.shp"))
        out = Path("web/vm-public/geo") / name
        topology = write_topology(args.mapshaper, shp, out)
        topology.replace(out.parent / f"{name}.json")
        out.rmdir()
        index = AreaIndex(full_chome(args.mapshaper, shp))
        print(name, add_estat_codes(csv_path, index), flush=True)


if __name__ == "__main__":
    main()
