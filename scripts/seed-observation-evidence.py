#!/usr/bin/env python3
"""Reproduce migration 0012 from public research JSON via the actual D1 desk write path."""

import argparse
import hashlib
import json
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "drizzle/0012_verified_observations.sql"
RESEARCH = ROOT / "public/research"
sys.path.insert(0, str(ROOT / "public/science"))
from discover import compact_history


def chunks(values, count, byte_limit):
    block = []
    used = 2
    for value in values:
        size = len(json.dumps(value, ensure_ascii=True).encode()) + 1
        if size > byte_limit:
            raise ValueError("A single input exceeds the native packet budget.")
        if block and (len(block) >= count or used + size > byte_limit):
            yield block
            block = []
            used = 2
        block.append(value)
        used += size
    if block:
        yield block


def dated_queries(report):
    """Only replay an actual contact, with the original measured retrieval/attempt time."""
    world = report["worldwide_inventory"]
    verified = []
    for query in world["query_reports"]:
        if query["status"] == "not_queried":
            continue
        if report.get("recorded_at"):
            # Named examples store each original adapter response time or attempted TAP time.
            verified.append(query)
            continue
        basis = query.get("time_basis") or query.get("checked_at_basis")
        if basis:
            if basis in (
                "archive_response",
                "retrieved",
                "retrieved_utc",
                "retrieved_unix",
                "last_attempt",
                "source",
                "source_reported",
                "archive_attempt",
                "provider_attempt",
                "source_timestamp",
                "archive_query",
            ):
                verified.append(query)
            continue
        # Legacy normalized packets recorded fallback timestamps for undated responses.
        # Publication responses and TAP adapter attempts have their own real timing.
        name = query["provider"]
        if (
            name.startswith(("CDS VizieR ", "Zenodo "))
            or name
            in (
                "SIMBAD identity",
                "DataCite",
                "NASA Exoplanet Archive references",
                "IVOA ObsCore registry",
            )
        ) or (
            name.startswith(("http://", "https://"))
            and urlsplit(name).hostname == urlsplit(query["query_url"]).hostname
        ):
            verified.append(query)
    return verified


def input_report(path):
    r = json.loads(path.read_text())
    target = r["target_id"]
    world = r["worldwide_inventory"]
    at = r.get("recorded_at") or r["inventory"]["queried_utc"]
    run = r["run_id"]
    coverage = r.get("coverage_packet")
    products = []
    if r.get("search_family") == "full_history_v2":
        coverage = compact_history(r)
        coverage["source_report"] = "/" + str(
            path.resolve().relative_to(ROOT / "public")
        )
        coverage["source_report_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        if not r.get("products"):
            coverage.update(
                outcome="insufficient", products=[], complete_for_profile=False
            )
        else:
            products = list(chunks(r["products"], 100, 45000))
    # Hash identities inside the native code. Distinct evidence about the same observation
    # must travel in different packets. Repeated identical source rows add no history.
    packets = []
    seen = set()
    keys = set()
    batch = []
    used = 2
    for row in world["observations"]:
        origin = row.get("origin_id") or row["url"]
        key = (row["provider"].lower(), origin)
        s = json.dumps(row, sort_keys=True, ensure_ascii=True)
        if s in seen:
            continue
        seen.add(s)
        size = len(s.encode()) + 1
        if batch and (key in keys or used + size > 35000 or len(batch) >= 65):
            packets.append({"records": batch, "providers": []})
            batch = []
            keys = set()
            used = 2
        batch.append(row)
        keys.add(key)
        used += size
    if batch:
        packets.append({"records": batch, "providers": []})
    providers = dated_queries(r)
    if (
        r.get("inventory", {}).get("mode") == "supplied_files"
        and not r["inventory"].get("live_queries_complete")
        and not world.get("enabled")
        and providers
    ):
        raise ValueError("Offline input unexpectedly claims fresh archive queries.")
    for group in chunks(providers, 65, 35000):
        packets.append({"records": [], "providers": group})
    if providers:
        at = max(
            [at] + [q["checked_at"] for q in providers],
            key=lambda d: datetime.fromisoformat(d),
        )
    return {
        "target": target,
        "run": run,
        "at": at,
        "observation_packets": packets,
        "coverage": coverage,
        "product_batches": products,
    }


def literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + value.replace("'", "''") + "'"


def statement(table, row, followups):
    cols = list(row)
    values = ",".join(literal(row[c]) for c in cols)
    prefix = "INSERT OR IGNORE INTO " + table + "(" + ",".join(cols) + ") "
    if table == "events":
        return (
            prefix
            + "SELECT "
            + values
            + " WHERE NOT EXISTS (SELECT 1 FROM events WHERE "
            + " AND ".join(k + "=" + literal(v) for k, v in row.items())
            + ")"
        )
    if table == "observation_records":
        # Backfill reports without displacing a newer live classification, or a prior analysis with a plain listing.
        return (
            prefix
            + "VALUES("
            + values
            + ") ON CONFLICT(id) DO UPDATE SET preferred=excluded.preferred,classification=excluded.classification,status=excluded.status,last_seen=excluded.last_seen WHERE observation_records.last_seen<excluded.last_seen AND NOT (observation_records.status IN ('analyzed','needs_reduction','ambiguous') AND excluded.status='found')"
        )
    if table == "tasks" and row["id"] in followups:
        follow = followups[row["id"]]
        condition = (
            "EXISTS(SELECT 1 FROM observation_records o WHERE o.id="
            + literal(follow["observation"])
            + " AND o.status="
            + literal(follow["reason"])
            + " AND substr(o.preferred,1,16)="
            + literal(row["id"].split("-")[-1])
            + ")"
        )
        active = (
            "EXISTS(SELECT 1 FROM observation_followup_tasks f JOIN tasks t ON t.id=f.task WHERE f.observation="
            + literal(follow["observation"])
            + " AND f.reason="
            + literal(follow["reason"])
            + " AND t.state IN ('Open','Taken'))"
        )
        return (
            prefix + "SELECT " + values + " WHERE " + condition + " AND NOT " + active
        )
    if table == "observation_followup_tasks":
        return (
            prefix
            + "SELECT "
            + values
            + " WHERE EXISTS(SELECT 1 FROM tasks WHERE id="
            + literal(row["task"])
            + ")"
        )
    return prefix + "VALUES(" + values + ")"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        action="append",
        help="Override the default public evidence files (for a partial local check).",
    )
    parser.add_argument("--output", type=Path, default=MIGRATION)
    a = parser.parse_args()
    paths = a.input or [
        RESEARCH / "full-history" / (id + ".json")
        for id in ("kic-11446443", "tic-33877907")
    ] + sorted((RESEARCH / "source-inventories").glob("harps-*.json"))
    inputs = [input_report(p) for p in paths]
    with TemporaryDirectory() as tmp:
        inp, out = Path(tmp) / "in.json", Path(tmp) / "out.json"
        inp.write_text(json.dumps(inputs))
        subprocess.run(
            ["node", "scripts/seed-observation-replay.mjs", str(inp), str(out)],
            cwd=ROOT,
            check=True,
        )
        rows = json.loads(out.read_text())
    statements = []
    lookup = {r["task"]: r for r in rows["observation_followup_tasks"]}
    for table, items in rows.items():
        if table in ("coverage", "coverage_batches", "coverage_manifests"):
            continue
        # Insert coverage data after observation records and tasks, independent of native packet order.
        for item in items:
            statements.append(statement(table, item, lookup))
    for table in ("coverage_manifests", "coverage_batches", "coverage"):
        for item in rows[table]:
            statements.append(statement(table, item, lookup))
    if any(len(s.encode()) >= 95000 for s in statements):
        raise ValueError("Migration statement exceeds 95 kB.")
    sql = ";\n--> statement-breakpoint\n".join(statements) + ";\n"
    with sqlite3.connect(":memory:") as db:
        db.execute("PRAGMA foreign_keys=ON")
        for p in sorted((ROOT / "drizzle").glob("*.sql")):
            if int(p.name[:4]) <= 11:
                db.executescript(p.read_text())

        def counts():
            return {
                t: db.execute("SELECT COUNT(*) FROM " + t).fetchone()[0] for t in rows
            }

        existing = counts()
        db.executescript(sql)
        before = counts()
        for t, records in rows.items():
            if before[t] - existing[t] != len(records):
                raise ValueError(
                    f"Seed exported {len(records)} {t} rows but installed {before[t] - existing[t]}."
                )
        db.executescript(sql)
        if counts() != before or db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Invalid or non-idempotent migration.")
    a.output.write_text(sql)
    print(", ".join(f"{t}={len(v)}" for t, v in rows.items()))
    print(
        f"{len(statements)} statements; maximum {max(len(s.encode()) for s in statements)} bytes"
    )


if __name__ == "__main__":
    main()
