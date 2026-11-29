"""Screen Hipparcos–Gaia astrometry for departures from constant proper motion."""

import argparse
import csv
import gzip
import hashlib
import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

SERVICE = "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv"
TABLE = "J/ApJS/254/42/catalog"
COLS = "HIP,Gaia,RA_ICRS,DE_ICRS,plx,pmRA,pmDE,pmRAhg,pmDEhg,chi2"
EXPECTED = 115346
LIMITS = [
    "HGCA measures motion of the photocentre. Stellar companions, perspective effects and measurement systematics can contribute.",
    "The constant-motion tail probability is conditional on the catalog error model. It is not a planet probability.",
    "An orbit, companion mass or exclusion requires additional measurements and a physical fit.",
]


def table_url(params):
    return (
        SERVICE
        + "?"
        + urlencode({"-source": TABLE, "-out": COLS, "-out.max": "unlimited", **params})
    )


def records(raw):
    lines = (
        s for s in raw.decode().splitlines() if s.strip() and not s.startswith("#")
    )
    reader = csv.DictReader(lines, delimiter="\t")
    if not reader.fieldnames or not set(COLS.split(",")).issubset(reader.fieldnames):
        raise ValueError("Missing HGCA archive columns.")
    for row in reader:
        if row["HIP"].strip().isdigit():
            yield {k: row[k].strip() for k in COLS.split(",")}


def assess(row):
    chi2 = float(row["chi2"])
    if not math.isfinite(chi2) or chi2 < 0:
        raise ValueError("Invalid catalog chi-square.")
    da = float(row["pmRA"]) - float(row["pmRAhg"])
    dd = float(row["pmDE"]) - float(row["pmDEhg"])
    parallax = float(row["plx"])
    return {
        "hip": int(row["HIP"]),
        "gaia_edr3": row["Gaia"],
        "ra_deg": float(row["RA_ICRS"]),
        "dec_deg": float(row["DE_ICRS"]),
        "constant_motion_chi2": chi2,
        "degrees_of_freedom": 2,
        "log10_null_tail": -chi2 / (2 * math.log(10)),
        "delta_pm_gaia_minus_long_baseline_mas_per_year": [da, dd],
        "projected_velocity_difference_kms": 4.74047 * math.hypot(da, dd) / parallax
        if parallax > 0
        else None,
    }


def read_table(params, cache):
    import world_observations as world

    url = table_url(params)
    p = world.fetch(url, Path(cache), 64 * 1024**2)
    raw = p.read_bytes()
    return list(records(raw)), {
        "url": url,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "checked_at": datetime.fromtimestamp(json.loads((p.parent / (hashlib.sha256(url.encode()).hexdigest() + ".cache.json")).read_text())["checked"], UTC).isoformat(),
    }


def gather_observations(target, cache):
    ids = [str(target.get(k) or "") for k in ("name", "catalog_id")] + list(
        target.get("aliases") or []
    )
    ids = [v.strip() for v in ids if isinstance(v, str)]
    hip = next(
        (m[1] for s in ids if (m := re.fullmatch(r"HIP[\s-]*(\d+)", s, re.IGNORECASE))),
        None,
    )
    gaia = next(
        (
            m[1]
            for s in ids
            if (m := re.fullmatch(r"Gaia\s+EDR3\s+(\d+)", s, re.IGNORECASE))
        ),
        None,
    )
    ra, dec = float(target["ra"]), float(target["dec"])
    params = (
        {"HIP": hip}
        if hip
        else {"Gaia": gaia}
        if gaia
        else {"-c": f"{ra} {dec}", "-c.rs": "15"}
    )
    rows, source = read_table(params, cache)
    obs = []
    for row in rows:
        m = assess(row)
        exact = bool(hip or gaia)
        if exact and (hip and m["hip"] != int(hip) or gaia and m["gaia_edr3"] != gaia):
            raise ValueError("HGCA identifier disagrees with supplied host.")
        obs.append(
            {
                "source": "Hipparcos–Gaia Catalog of Accelerations",
                "kind": "astrometry",
                "instrument": "Hipparcos and Gaia EDR3",
                "association": "exact_identifier" if exact else "position_cone",
                "obs_id": "HIP " + str(m["hip"]),
                "url": source["url"],
                "source_url": source["url"],
                "hgca_measurement": m,
                "source_sha256": source["sha256"],
                "title": f"HIP {m['hip']}: calibrated constant-motion chi-square {m['constant_motion_chi2']} for 2 degrees of freedom.",
            }
        )
    return {
        "observations": obs,
        "sources": [
            {
                "name": "HGCA EDR3",
                "service_url": source["url"],
                "queries": [source["url"]],
                "checked_at": source["checked_at"],
                "status": "complete",
                "row_count": len(rows),
            }
        ],
        "status": "complete",
        "scope": {"lookup": params, "limitations": LIMITS},
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, default=Path("hgca-cache"))
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--hip", type=int)
    g.add_argument("--all", action="store_true")
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--measurements",
        type=Path,
        help="Optional full per-source numerical results as gzipped JSON lines.",
    )
    args = p.parse_args()
    rows, source = read_table({} if args.all else {"HIP": str(args.hip)}, args.cache)
    values = [assess(r) for r in rows]
    if args.all and (
        len(values) != EXPECTED
        or len({(r["hip"], r["gaia_edr3"]) for r in values}) != EXPECTED
    ):
        raise ValueError(
            "The source table does not reconcile to the published EDR3 release."
        )
    if args.hip and (not values or any(v["hip"] != args.hip for v in values)):
        raise ValueError("The returned rows do not match the requested HIP identifier.")
    report = {
        "source": source,
        "catalog": TABLE,
        "rows": len(rows),
        "limitations": LIMITS,
        "null_tail_counts": {
            str(p): sum(r["log10_null_tail"] <= math.log10(p) for r in values)
            for p in (0.05, 0.001, 1e-5)
        },
    }
    if args.all:
        report["reproduce"] = (
            "python science/hgca.py --all --output hgca-summary.json --measurements hgca-results.jsonl.gz"
        )
    else:
        report["measurements"] = values
    if args.measurements:
        with gzip.open(args.measurements, "wt") as f:
            for r in values:
                f.write(json.dumps(r, allow_nan=False) + "\n")
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
