#!/usr/bin/env python3
"""Refresh the complete ground-survey queue using NASA's product metadata, without fetching light curves."""

import argparse
import base64
import hashlib
import json
import struct
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
TAP = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
CELL = struct.Struct("<HHH")
SURVEYS = {
    "superwasp": (
        "SuperWASP",
        "superwasptimeseries",
        "sourceid",
        "tile",
        "hjdstart",
        "hjdstop",
        "10.26133/NEA9",
    ),
    "kelt": (
        "KELT",
        "kelttimeseries",
        "kelt_sourceid",
        "kelt_field",
        "bjdstart",
        "bjdstop",
        "10.26133/NEA8",
    ),
}
KEYS = {
    "superwasp": ["sourceid"],
    "kelt": ["kelt_sourceid", "kelt_orientation", "proc_type", "kelt_proc_version"],
}


def tap_url(sql):
    return TAP + "?" + urlencode({"QUERY": sql, "FORMAT": "json"})


def query(sql):
    with urlopen(tap_url(sql), timeout=300) as response:
        rows = json.load(response)
    if not isinstance(rows, list):
        raise TypeError(f"Unexpected TAP response for {sql}")
    return rows


def queries_for(key):
    _, table, object_id, field, start, end, _ = SURVEYS[key]
    grouped = (
        "SELECT FLOOR(ra) AS ra_bin,FLOOR(dec) AS dec_bin,COUNT(*) AS n FROM " + table
    )
    group_by_position = " GROUP BY FLOOR(ra),FLOOR(dec)"
    preferred = f" WHERE npts>=1000 AND {end}-{start}>=90"
    sql = {
        "total": f"SELECT COUNT(*) AS n FROM {table}",
        "cells": grouped + group_by_position,
        "priority_cells": grouped + preferred + group_by_position,
        "priority_total": f"SELECT COUNT(*) AS n FROM {table}" + preferred,
        "fields": f"SELECT {field}, COUNT(*) AS n FROM {table} GROUP BY {field} ORDER BY {field}",
        "bounds": f"SELECT MIN(ra) AS ra_min,MAX(ra) AS ra_max,MIN(dec) AS dec_min,MAX(dec) AS dec_max FROM {table}",
        "holdings": f"SELECT COUNT(DISTINCT {object_id}) AS ids,COUNT(ra) AS ra_present,COUNT(dec) AS dec_present,"
        f"MIN({start}) AS first_date,MAX({end}) AS last_date,MIN(npts) AS min_points,MAX(npts) AS max_points FROM {table}",
        "null_keys": f"SELECT COUNT(*) AS n FROM {table} WHERE "
        + " OR ".join(c + " IS NULL" for c in KEYS[key]),
    }
    if key == "kelt":
        columns = ",".join(KEYS[key])
        sql["duplicate_keys"] = (
            f"SELECT TOP 1 {columns},COUNT(*) AS n FROM {table} GROUP BY {columns} HAVING COUNT(*)>1"
        )
        sql["reductions"] = (
            f"SELECT proc_type,kelt_orientation,kelt_proc_version,COUNT(*) AS n FROM {table} "
            "GROUP BY proc_type,kelt_orientation,kelt_proc_version"
        )
    return sql


def cell_counts(rows):
    cells = {}
    for row in rows:
        ra, dec = row["ra_bin"], row["dec_bin"]
        if ra is None or dec is None or not (0 <= ra < 360 and -90 <= dec <= 90):
            raise ValueError(
                f"Unmapped archive coordinate {ra}, {dec}. Review new holdings before replacing the index."
            )
        # The north pole belongs to the last declination bin.
        cell = int(ra) * 180 + min(int(dec) + 90, 179)
        cells[cell] = cells.get(cell, 0) + row["n"]
    return cells


def encoded(data):
    return base64.b64encode(data).decode("ascii")


def compile_survey(key, replies, snapshot_time):
    name, table, _, _, _, _, doi = SURVEYS[key]
    located = cell_counts(replies["cells"])
    priority = cell_counts(replies["priority_cells"])
    total = replies["total"][0]["n"]
    preferred_count = replies["priority_total"][0]["n"]
    holdings = replies["holdings"][0]
    bounds = replies["bounds"][0]
    if not (
        0 <= bounds["ra_min"] <= bounds["ra_max"] < 360
        and -90 <= bounds["dec_min"] <= bounds["dec_max"] <= 90
    ):
        raise ValueError(f"{name}: archive positions fall outside the ICRS domain")
    if not (
        sum(located.values())
        == sum(r["n"] for r in replies["fields"])
        == holdings["ra_present"]
        == holdings["dec_present"]
        == total
        and total > 0
        and sum(priority.values()) == preferred_count
    ):
        raise ValueError(
            f"{name}: grouped rows, priority rows or coordinate counts do not reconcile. Retry snapshot."
        )
    if (
        replies["null_keys"][0]["n"]
        or replies.get("duplicate_keys")
        or (key == "superwasp" and holdings["ids"] != total)
    ):
        raise ValueError(f"{name}: product cursor is not unique and non-null")
    if any(count > located.get(cell, 0) for cell, count in priority.items()):
        raise ValueError(f"{name}: inconsistent priority count")
    cells = sorted(located)
    packed = b"".join(
        CELL.pack(cell, located[cell], priority.get(cell, 0)) for cell in cells
    )
    # Smoothing stops tiny cells containing a single high-cadence curve monopolising the queue.
    rank = sorted(
        range(len(cells)),
        key=lambda i: (
            -priority.get(cells[i], 0) / (located[cells[i]] + 32),
            -priority.get(cells[i], 0),
            cells[i],
        ),
    )
    packed_rank = struct.pack(f"<{len(rank)}H", *rank)
    index_sha256 = hashlib.sha256(
        table.encode() + b"\0" + packed + packed_rank
    ).hexdigest()
    # A new inspection must not inherit completed cursors solely because cell counts happen to match.
    version = hashlib.sha256((snapshot_time + "|" + index_sha256).encode()).hexdigest()
    index = {
        "mission": name,
        "table": table,
        "total": len(cells),
        "products": total,
        "distinct_source_ids": holdings["ids"],
        "inventory_version": version,
        "matrix_sha256": index_sha256,
        "cells": encoded(packed),
        "rank": encoded(packed_rank),
    }
    report = {
        "mission": name,
        "table": table,
        "doi": doi,
        "inventory_version": version,
        "matrix_sha256": index_sha256,
        "archive_product_rows": total,
        "nonempty_partitions": len(cells),
        "priority_product_rows": preferred_count,
        "native_field_count": len(replies["fields"]),
        "native_fields": replies["fields"],
        "holdings": holdings,
        "coordinate_bounds_deg": replies["bounds"][0],
        "time_columns": "hjdstart/hjdstop, HJD UTC"
        if key == "superwasp"
        else "bjdstart/bjdstop, as supplied by KELT",
        "order_columns": KEYS[key],
        "null_product_keys": 0,
        "duplicate_product_keys": 0,
        "queries": {k: tap_url(sql) for k, sql in queries_for(key).items()},
    }
    if key == "kelt":
        report["timestamp_warning"] = (
            "Some catalogue dates precede KELT operations. The extrema above reproduce the archive metadata; use quality-checked original cadence times for an astrophysical baseline."
        )
    if "reductions" in replies:
        report["product_reductions"] = replies["reductions"]
    return index, report


def emit(path, obj):
    blob = (json.dumps(obj, separators=(",", ":"), ensure_ascii=True) + "\n").encode()
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(blob)
    tmp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    index, surveys = {}, {}
    checked_at = datetime.now(UTC).isoformat()
    for key in SURVEYS:
        requests = queries_for(key)
        with ThreadPoolExecutor(max_workers=3) as pool:
            rows = dict(zip(requests, pool.map(query, requests.values())))
        index[key], surveys[key] = compile_survey(key, rows, checked_at)
    report = {
        "schema": "ground-survey-inventory/1",
        "checked_at": checked_at,
        "provider": "NASA Exoplanet Archive",
        "scope": "All catalogue rows in the named public TAP tables at inspection time; no sky, brightness, target-list, duration or number-of-observations cut. Counts describe archived light-curve products.",
        "partition": "One-degree equatorial cells with archive positions in [ra,ra+1) and [dec,dec+1). The north-pole edge is closed. Empty cells have no assignments. Independently queried table totals and native field counts reconcile.",
        "rank": "Priority counts products with at least 1,000 points over at least 90 days in archive metadata. Cells sort by priority count divided by (all product rows plus 32), then priority count, then sky coordinate. Every other product in these tables stays eligible.",
        "cadence_note": "Absolute time extrema and counts come from catalogue metadata. Validate timestamps, gaps, uncertainties and flags in original files before fitting. Alternative reductions and overlapping sky fields may represent the same star or exposures.",
        "attribution": "These data are made available to the community through the Exoplanet Archive on behalf of the KELT project team. SuperWASP Data Release 1 is provided by the WASP Consortium through the NASA Exoplanet Archive.",
        "surveys": surveys,
    }
    emit(args.root / "data/ground-survey-index.json", index)
    emit(args.root / "public/research/ground-survey-inventory.json", report)
    print({survey: (v["total"], v["products"]) for survey, v in index.items()})


if __name__ == "__main__":
    main()
