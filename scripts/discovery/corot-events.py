"""Index the six published Deleuil et al. CoRoT transit catalogue tables by native ID."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

SOURCE = "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv?" + urlencode(
    {"-source": "J/A+A/619/A97", "-out.all": "", "-out.max": "unlimited"}
)
DEST = (
    Path(__file__).resolve().parents[2] / "public/research/corot/transit-catalog.json"
)
SCHEMA = [
    "corot_id",
    "table",
    "run",
    "nature",
    "epoch_bjd",
    "period_days",
    "duration_hours",
    "depth_percent",
    "period_qualifier",
]


def build(data):
    rows, tables = [], {}
    table = None
    for line in data.decode("utf-8").splitlines():
        if line.startswith("#Name: J/A+A/619/A97/tablea"):
            table = int(line[-1])
        elif line.startswith("#Title: ") and table is not None:
            tables[table] = line[8:]
        elif line.startswith("CoRoT\t"):
            keys = line.split("\t")
        elif line[:9].isdigit() and line[9:10] == "\t":
            record = dict(zip(keys, map(str.strip, line.split("\t")), strict=True))
            r = [
                int(record["CoRoT"]),
                table,
                record["Run"],
                record.get("Nature") or record.get("Type") or "",
            ]
            for name in ["Epoch", "Per", "Dur", "Depth"]:
                r.append(float(record[name]) if record.get(name) else None)
            r.append(record.get("l_Per", ""))
            rows.append(r)
    counts = Counter(row[1] for row in rows)
    if set(counts) != set(range(1, 7)) or counts[2] != 570:
        raise ValueError("Incomplete published catalogue")
    return {
        "source": SOURCE,
        "sha256": hashlib.sha256(data).hexdigest(),
        "tables": tables,
        "counts": counts,
        "fields": SCHEMA,
        "rows": sorted(rows, key=lambda r: r[0]),
        "scope": "Deleuil et al. 2018, A&A 619 A97, all six VizieR tables by exact CoRoT identifier. Nature codes and single-event period bounds are preserved as published. BJD has no explicitly specified time scale in the table metadata.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--response", type=Path)
    args = p.parse_args()
    data = (
        args.response.read_bytes()
        if args.response
        else urlopen(SOURCE, timeout=90).read()
    )
    result = build(data)
    DEST.write_text(json.dumps(result, separators=(",", ":")) + "\n")
    print(result["counts"], "hosts", len({r[0] for r in result["rows"]}))
