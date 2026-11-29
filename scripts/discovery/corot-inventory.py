"""Build the complete CoRoT N2-4.4 exoplanet-channel assignment index from CDS."""

import argparse
import gzip
import hashlib
import json
import re
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = "https://vizier.cfa.harvard.edu/ftp/cats/B/corot/"
FILENAME = re.compile(
    r"N2-4\.4/(\d{4})/(\d{2})/(\d{2})/EN2_STAR_(MON|CHR|IMAG)_(\d{10})_(\d{8}T\d{6})_(\d{8}T\d{6})\.fits"
)


def build(catalog, readme, dest):
    declared = int(re.search(rb"^Faint_star\.dat\s+\d+\s+(\d+)\s", readme, re.MULTILINE)[1])
    hosts, names, position_changes = {}, set(), {}
    patterns, counts = {}, Counter()
    with gzip.open(catalog, "rt", encoding="ascii") as rows:
        for line in rows:
            path = line[20:120].strip()
            match = FILENAME.fullmatch(path)
            host = int(line[193:202])
            run = line[203:208].strip()
            ra, dec = [
                round(float(line[a:b]) * 100000) for a, b in [(233, 242), (243, 252)]
            ]
            if (
                not match
                or int(match[5]) != host
                or path in names
                or "".join(match.group(1, 2, 3)) != match[6][:8]
                or not 0 <= ra < 36000000
                or abs(dec) > 9000000
            ):
                raise ValueError("Unexpected or duplicate catalogue record: " + path)
            names.add(path)
            spec = (run, match[4], match[6], match[7])
            i = patterns.setdefault(spec, len(patterns))
            row = hosts.setdefault(host, [host, ra, dec])
            if (ra, dec) != tuple(row[1:3]):
                position_changes.setdefault(host, {})[i] = [ra, dec]
            row.append(i)
            counts[run] += 1
    if len(names) != declared:
        raise ValueError(f"ReadMe expects {declared} records; found {len(names)}")
    dest.mkdir(parents=True, exist_ok=True)
    ordered = sorted(hosts.values())
    shards = []
    step = 8192
    for start in range(0, len(ordered), step):
        group = ordered[start : start + step]
        filename = f"hosts/{start // step:02}.json.gz"
        buf = gzip.compress(
            json.dumps(group, separators=(",", ":")).encode(), compresslevel=9, mtime=0
        )
        f = dest / filename
        f.parent.mkdir(exist_ok=True)
        f.write_bytes(buf)
        shards.append(
            {
                "path": filename,
                "start": start,
                "length": len(group),
                "min_id": group[0][0],
                "max_id": group[-1][0],
                "sha256": hashlib.sha256(buf).hexdigest(),
            }
        )
    result = {
        "release": "CDS B/corot N2-4.4",
        "source_url": ARCHIVE + "Faint_star.dat.gz",
        "catalog_sha256": hashlib.sha256(catalog.read_bytes()).hexdigest(),
        "readme_url": ARCHIVE + "ReadMe",
        "readme_sha256": hashlib.sha256(readme).hexdigest(),
        "hosts": len(ordered),
        "products": len(names),
        "product_coordinate_changes": position_changes,
        "runs": dict(sorted(counts.items())),
        "product_base_url": ARCHIVE + "files/",
        "templates": list(patterns),
        "shards": shards,
        "shard_size": step,
        "scope": "Every unique faint-star product in the CDS N2-4.4 observation log. Rows are grouped by the native CoRoT ID and sorted by ID. Three product types and all runs are included. Other data releases and the separate bright-star channel are outside this index.",
    }
    (dest / "inventory.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--catalog", type=Path)
    p.add_argument("--readme", type=Path)
    p.add_argument("--out", type=Path, default=ROOT / "public/research/corot")
    a = p.parse_args()
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        catalog = a.catalog or Path(d) / "catalog.gz"
        if not a.catalog:
            urllib.request.urlretrieve(ARCHIVE + "Faint_star.dat.gz", catalog)
        readme = (
            a.readme.read_bytes()
            if a.readme
            else urllib.request.urlopen(ARCHIVE + "ReadMe", timeout=90).read()
        )
        v = build(catalog, readme, a.out)
        print(v["hosts"], v["products"], len(v["runs"]))
