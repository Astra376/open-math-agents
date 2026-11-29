#!/usr/bin/env python3
"""Discover and stage observations in sky regions without a target catalogue.

python sky-observations.py --ra 10.685 --dec 41.269 --radius 0.02 --out work
python sky-observations.py stage --out work --packet obs-...
python sky-observations.py associate --out work --measurements measured-sources.jsonl
python sky-observations.py sync --out work --import-region --dry-run
ATLAS_KEY=... python sky-observations.py sync --out work --import-region
# Attach to a bounded existing blind field with --target FIELD_ID instead.

Use Python 3.11+ and the science client bundle. Install the public
science requirements (NumPy, SciPy and Astropy) for binary archive tables,
the desk client and published TESS tile geometry. Stage and associate use
the Python standard library.

Scan writes manifest.json, observations.jsonl, source-status.jsonl and a
resumable SQLite index. The default scope queries ObsCore tables, image and
spectrum services, and registered planet-related Simple Cone Search catalogues.
The service cap rotates across these families on repeated passes. Catalogue
rows are measurements tables. Cone Search accepts sky coordinates and has
no standard epoch filter. Undated matches in a date-limited search remain
unverified. Repeat the scan to advance to new cells. Use --retry-partial to
continue pending services and archive pages.
Use a new output directory to take a fresh archive snapshot.

Stage writes original bytes and a SHA-256 receipt below staged/. Run the
packet's method-specific reduction to produce measured-sources.jsonl.
Association checks localized sources, uncertainty, proper motion, crowding
and optional period/phase agreement. A source list limits the neighbor test.

Sync adds archive evidence and actual per-service query statuses to a public
sky-region target. Use --target FIELD_ID to attach to an existing compatible
field. Records requiring reduction or disambiguation open collaborative
follow-up assignments. The dry run requires no credentials. For a public
write, supply ATLAS_KEY through the environment; use --site for a different
desk. Repeating the same prepared data reuses its content-derived run ID.
The printed observation-index and follow-up URLs lead to the public records.
An orchestrator holding the lease can pass --target ID --lease LEASE and
optionally --dossier FILE. It remains responsible for heartbeat and release.
"""

import argparse
import contextlib
import functools
import hashlib
import ipaddress
import itertools
import json
import math
import os
import socket
import sqlite3
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    Request,
    build_opener,
    getproxies,
    proxy_bypass,
)

SCIENCE_DIR = str(Path(__file__).resolve().parent)
if SCIENCE_DIR not in sys.path:
    sys.path.insert(0, SCIENCE_DIR)

PROFILE = "sky-observations/1"
REGIONAL_FAMILIES = ("tap", "image_spectrum", "catalog")
DEFAULT_REGIONAL_SERVICE_LIMIT = 24
TYPES = {
    "image",
    "cube",
    "spectrum",
    "sed",
    "timeseries",
    "visibility",
    "event",
    "measurements",
}
WORK = {
    "image": (
        "extract_field_sources",
        [
            "calibrate_image",
            "register_astrometry",
            "measure_source_positions_and_fluxes",
            "compare_independent_epochs",
            "test_blends_and_moving_objects",
        ],
    ),
    "cube": (
        "inspect_cube_axes",
        [
            "identify_time_spectral_and_spatial_axes",
            "calibrate_and_extract_per_source",
            "check_centroid_and_background",
            "compare_independent_epochs",
        ],
    ),
    "timeseries": (
        "inspect_time_series",
        [
            "identify_source_and_aperture",
            "verify_time_scale_and_units",
            "fit_variability_and_transits",
            "test_withheld_ephemeris",
            "check_centroid_and_blends",
        ],
    ),
    "spectrum": (
        "measure_spectrum",
        [
            "identify_source_and_spectral_resolution",
            "check_wavelength_calibration_and_barycentric_frame",
            "estimate_rv_and_error_if_resolved",
            "test_activity_and_line_shapes",
            "compare_independent_epochs_and_instruments",
        ],
    ),
    "visibility": (
        "analyze_visibility",
        [
            "verify_baseline_wavelength_and_calibrator",
            "fit_source_and_companion_model",
            "test_independent_baselines",
        ],
    ),
    "sed": (
        "inspect_sed",
        [
            "verify_source_and_blends",
            "check_units_and_extinction",
            "compare_stellar_and_contaminant_models",
        ],
    ),
    "event": (
        "inspect_event_list",
        [
            "verify_event_coordinates_and_clock",
            "filter_instrument_background",
            "extract_source_and_control_time_series",
        ],
    ),
    "measurements": (
        "inspect_measurement_table",
        [
            "resolve_observable_units_and_source_identity",
            "test_calibration_and_systematics",
            "compare_independent_epochs",
        ],
    ),
}


def utc():
    return datetime.now(UTC).isoformat()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def jsonstr(value):
    return json.dumps(
        value, allow_nan=False, sort_keys=True, separators=(",", ":"), default=str
    )


def stable_id(parts):
    return hashlib.sha256(jsonstr(parts).encode()).hexdigest()[:32]


def write_json(path, data):
    with atomic(path) as handle:
        json.dump(data, handle, indent=2, sort_keys=True, allow_nan=False)
        handle.write("\n")


@contextlib.contextmanager
def atomic(path, binary=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "wb" if binary else "w"
    with tempfile.NamedTemporaryFile(mode, dir=path.parent, delete=False) as handle:
        name = handle.name
        try:
            yield handle
            handle.flush()
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)


def separation(ra, dec, ra2, dec2):
    a, d, b, e = map(math.radians, (ra, dec, ra2, dec2))
    h = (
        math.sin((d - e) / 2) ** 2
        + math.cos(d) * math.cos(e) * math.sin((a - b) / 2) ** 2
    )
    return math.degrees(2 * math.asin(math.sqrt(max(0, min(1, h)))))


def offset(ra, dec, distance, angle):
    a, d = map(math.radians, (ra, dec))
    east = math.sin(distance) * math.sin(angle)
    north = math.sin(distance) * math.cos(angle)
    centre = math.cos(distance)
    x = math.cos(a) * (centre * math.cos(d) - north * math.sin(d)) - east * math.sin(a)
    y = math.sin(a) * (centre * math.cos(d) - north * math.sin(d)) + east * math.cos(a)
    z = centre * math.sin(d) + north * math.cos(d)
    return math.degrees(math.atan2(y, x)) % 360, math.degrees(
        math.atan2(z, math.hypot(x, y))
    )


def rings(radius, tile):
    if radius <= tile:
        return [(0, 1, radius)]
    r, limit = map(math.radians, (radius, tile))
    count = math.ceil(r / limit)
    width = r / count
    # Every point can reach the nearest ring centre by a radial displacement
    # <= width/2 and an azimuthal arc <= pi*sin(mid)/n, including at the poles.
    return [
        (
            (i + 0.5) * width,
            max(
                1,
                math.ceil(math.pi * math.sin((i + 0.5) * width) / (limit - width / 2)),
            ),
            tile,
        )
        for i in range(count)
    ]


def cells(ra, dec, layout):
    index = 0
    for mid, n, tile in layout:
        for j in range(n):
            a, d = offset(ra, dec, mid, j * math.tau / n)
            yield index, a, d, tile, math.degrees(mid)
            index += 1


def within_region(row, scope, cell):
    a = number(row.get("s_ra", row.get("ra")))
    d = number(row.get("s_dec", row.get("dec")))
    if (
        a is not None
        and d is not None
        and separation(scope["ra"], scope["dec"], a, d) <= scope["radius"]
    ):
        return "observation_center_inside"
    if row.get("protocol") != "sia1" and cell[4] + cell[3] <= scope["radius"] + 1e-10:
        return "provider_overlap_in_requested_region"
    shape = str(row.get("s_region") or "").replace(",", " ").split()
    if shape and shape[0].lower() == "circle":
        coords = shape[1:]
        if coords and coords[0].upper() == "ICRS":
            coords = coords[1:]
        if len(coords) == 3 and all(number(v) is not None for v in coords):
            a, d, r = map(float, coords)
            if -90 <= d <= 90 and 0 <= r <= 180:
                return (
                    "footprint_overlap"
                    if separation(scope["ra"], scope["dec"], a, d)
                    <= scope["radius"] + r
                    else "outside"
                )
    return "boundary_overlap_unverified"


def identity(row):
    if row.get("catalog_ivoid") and row.get("origin_id"):
        # The same catalogue row can appear through adjacent cells' query URLs.
        return "obs-" + stable_id(["catalog-row", row["origin_id"]])
    if row.get("asset_id"):
        return "obs-" + stable_id(["archive-asset", row["asset_id"]])
    did = row.get("obs_publisher_did") or row.get("publisher_did")
    if did:
        return "obs-" + stable_id(["publisher-dataset", did])
    key = [
        row.get(k)
        for k in (
            "service_url",
            "obs_collection",
            "obs_id",
            "dataproduct_type",
            "access_url",
        )
    ]
    if not key[2] or not key[4]:
        key.extend(
            row.get(k)
            for k in (
                "s_ra",
                "s_dec",
                "t_min",
                "t_max",
                "em_min",
                "em_max",
                "access_format",
                "calib_level",
            )
        )
    if not any(key[1:]):
        key.append(row)
    return "obs-" + stable_id(key)


def public_rights(record):
    rights = str(
        record.get("data_rights")
        or record.get("access_rights")
        or record.get("rights")
        or ""
    ).lower()
    return rights in ("", "unknown", "public", "open", "unrestricted")


def direct_products(row):
    products = []
    kind = str(row.get("access_kind") or "").lower()
    if kind == "direct" and row.get("access_url") and public_rights(row):
        products.append(
            {
                "url": row["access_url"],
                "format": row.get("access_format"),
                "semantics": "#this",
            }
        )
    for link in row.get("data_links") or []:
        semantics = str(link.get("semantics") or "").rsplit("#", 1)[-1].lower()
        if (
            semantics in ("this", "science")
            and link.get("url")
            and public_rights(row)
            and public_rights(link)
            and not link.get("service_def")
            and not link.get("error_message")
        ):
            products.append(
                {
                    "url": link["url"],
                    "format": link.get("content_type"),
                    "semantics": link.get("semantics"),
                }
            )
    return list(
        {
            p["url"]: p
            for p in products
            if urlsplit(str(p["url"])).scheme in ("http", "https")
        }.values()
    )


def packet(row, scope, cell):
    if row.get("is_simulation"):
        return None
    catalog = row.get("classification") == "catalog" and row.get("catalog_ivoid")
    relation = (
        tile_overlap(row, scope["field_geometry"])
        if scope.get("field_geometry")
        else within_region(row, scope, cell)
    )
    if catalog:
        a, d = number(row.get("s_ra")), number(row.get("s_dec"))
        if a is None or d is None or not 0 <= a < 360 or not -90 <= d <= 90:
            relation = "catalog_position_unverified"
        elif scope.get("field_geometry"):
            relation = (
                "catalog_position_inside_tile"
                if relation == "observation_center_inside_tile"
                else "outside"
            )
        else:
            relation = (
                "catalog_position_inside"
                if separation(scope["ra"], scope["dec"], a, d) <= scope["radius"]
                else "outside"
            )
    if relation == "outside":
        return None
    start = number(row.get("t_min", row.get("time_min_mjd")))
    end = number(row.get("t_max", row.get("time_max_mjd")))
    if (
        scope["start_mjd"] is not None and end is not None and end < scope["start_mjd"]
    ) or (
        scope["end_mjd"] is not None and start is not None and start > scope["end_mjd"]
    ):
        return None
    kind = str(row.get("dataproduct_type") or "unknown").lower()
    if (
        scope["product_types"]
        and kind != "unknown"
        and kind not in scope["product_types"]
    ):
        return None
    task, steps = WORK.get(
        kind,
        ("classify_observation", ["inspect_metadata", "identify_supported_observable"]),
    )
    required = [
        "product_sha256",
        "observable_units_and_frame",
        "measured_source_position_or_unresolved",
        "calibration_and_uncertainty",
        "source_localization_evidence",
        "independent_observation_test",
    ]
    if catalog:
        task = "inspect_catalog_entry"
        steps = [
            "check_catalog_column_definitions_and_epoch",
            "crossmatch_position_and_identifier",
            "resolve_links_to_observations_or_publications",
            "verify_measurements_against_original_data",
        ]
        required = [
            "catalog_row_identifier",
            "catalog_response_sha256",
            "source_association",
            "observation_provenance",
        ]
    return {
        "packet_id": identity(row),
        "profile": PROFILE,
        "product_type": kind,
        "archive_row": row,
        "archive_services": [row["service_url"]] if row.get("service_url") else [],
        "region_relation": relation,
        "time_mjd": {
            "start": start,
            "end": end,
            "coverage": "bounded"
            if start is not None and end is not None
            else "unknown_or_one_sided",
        },
        "original_products": direct_products(row),
        "assignment": {
            "kind": task,
            "steps": steps,
            "state": "unassessed",
            "required_outputs": required,
        },
        "rights_status": row.get("data_rights")
        or row.get("access_rights")
        or "unknown",
        "source_identity": "catalog_entry_requires_crossmatch"
        if catalog
        else "unlocalized_archive_observation",
        "analyzed": False,
    }


def database(out):
    out.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(out / "scan.sqlite")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS cells (id INTEGER PRIMARY KEY, status TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sightings (cell INTEGER, product TEXT, PRIMARY KEY(cell,product));
        CREATE INDEX IF NOT EXISTS sighting_product ON sightings(product);
    """)
    return conn


def record_cell(db, scope, cell, response):
    idx = cell[0]
    services = list(response.get("services") or [])
    registry = response.get("registry") or {}
    families = registry.get("families") or {}
    # A time-limited pass can end before a family opens its cache.
    # Retain that family's last inventory, separately from today's failed or pending attempt.
    deferred = [
        name
        for name, entry in families.items()
        if entry.get("status") in ("pending", "unavailable")
        and not entry.get("service_counts")
    ]
    if deferred:
        old = db.execute("SELECT payload FROM cells WHERE id=?", (idx,)).fetchone()
        if old:
            previous = json.loads(old[0])
            for name in deferred:
                prior = (previous.get("registry", {}).get("families") or {}).get(name)
                if prior:
                    families[name]["last_progress"] = prior.get("last_progress", prior)
                    services.extend(
                        s
                        for s in previous.get("services", [])
                        if s.get("archive_family") == name
                    )
    status = (
        "complete"
        if response.get("status") == "complete"
        and registry.get("status") in ("complete", "explicit")
        and services
        and all(
            s.get("status") in ("complete", "outside_footprint", "excluded_type")
            and not s.get("truncated")
            for s in services
        )
        else "partial"
    )
    accepted = 0
    returned = 0
    unknown_catalog_epochs = 0
    if status == "complete":
        db.execute(
            "CREATE TEMP TABLE IF NOT EXISTS current_sightings (id TEXT PRIMARY KEY)"
        )
        db.execute("DELETE FROM current_sightings")
    for row in response.get("observations") or []:
        returned += 1
        p = packet(row, scope, cell)
        if p is None:
            continue
        if row.get("catalog_ivoid") and (
            (scope["start_mjd"] is not None and p["time_mjd"]["end"] is None)
            or (scope["end_mjd"] is not None and p["time_mjd"]["start"] is None)
        ):
            unknown_catalog_epochs += 1
        old = db.execute(
            "SELECT payload FROM records WHERE id=?", (p["packet_id"],)
        ).fetchone()
        if old:
            prev = json.loads(old[0])
            p["archive_services"] = sorted(
                set(prev["archive_services"] + p["archive_services"])
            )
            p["original_products"] = list(
                {
                    a["url"]: a
                    for a in prev["original_products"] + p["original_products"]
                }.values()
            )
            if (
                prev["region_relation"] != "boundary_overlap_unverified"
                and p["region_relation"] == "boundary_overlap_unverified"
            ):
                p["region_relation"] = prev["region_relation"]
        db.execute(
            "INSERT OR REPLACE INTO records VALUES(?,?)", (p["packet_id"], jsonstr(p))
        )
        db.execute("INSERT OR IGNORE INTO sightings VALUES(?,?)", (idx, p["packet_id"]))
        if status == "complete":
            db.execute(
                "INSERT OR IGNORE INTO current_sightings VALUES(?)", (p["packet_id"],)
            )
        accepted += 1
    if unknown_catalog_epochs:
        status = "partial"
        if "catalog" in families:
            families["catalog"].update(
                coverage_status="partial", unverified_epoch_rows=unknown_catalog_epochs
            )
    if status == "complete":
        db.execute(
            "DELETE FROM sightings WHERE cell=? AND product NOT IN (SELECT id FROM current_sightings)",
            (idx,),
        )
    info = {
        "cell": idx,
        "center_ra_deg": cell[1],
        "center_dec_deg": cell[2],
        "radius_deg": cell[3],
        "status": status,
        "registry": registry,
        "services": services,
        "backend_scope": response.get("scope"),
        "archive_pass": response.get("archive_pass", 0),
        "error": response.get("error"),
        "archive_response_rows": returned,
        "accepted_rows_before_deduplication": accepted,
        "queried_at": utc(),
    }
    db.execute(
        "INSERT OR REPLACE INTO cells VALUES(?,?,?)", (idx, status, jsonstr(info))
    )


def export(db, out, scope, total, budget):
    statuses = dict(db.execute("SELECT status,COUNT(*) FROM cells GROUP BY status"))
    visited = sum(statuses.values())
    n = direct = 0
    kinds = Counter()
    with atomic(out / "observations.jsonl") as fp:
        for key, payload, observed_in in db.execute(
            "SELECT r.id,r.payload,group_concat(s.cell) FROM records r JOIN sightings s ON r.id=s.product GROUP BY r.id ORDER BY r.id"
        ):
            p = json.loads(payload)
            p["cells"] = sorted(map(int, observed_in.split(",")))
            fp.write(jsonstr(p) + "\n")
            n += 1
            kinds[p["product_type"]] += 1
            direct += bool(p["original_products"])
    with atomic(out / "source-status.jsonl") as fp:
        for (p,) in db.execute("SELECT payload FROM cells ORDER BY id"):
            fp.write(p + "\n")
    completed = statuses.get("complete", 0)
    result = {
        "schema": PROFILE,
        "updated_at": utc(),
        "scope": scope,
        "last_run_limits": budget,
        "status": "complete_within_queried_registry_scope"
        if completed == total
        else "partial",
        "planned_cells": total,
        "visited_cells": visited,
        "complete_cells": completed,
        "unvisited_cells": total - visited,
        "partial_cells": visited - completed,
        "unique_observation_packets": n,
        "packets_with_original_anonymous_access_urls": direct,
        "product_types": dict(kinds),
        "local_ingestion": {
            "packets": "observations.jsonl",
            "service_results": "source-status.jsonl",
            "resume": "scan.sqlite",
            "stage_command": "python sky-observations.py stage --out WORK --packet PACKET_ID",
        },
        "coverage_limits": [
            "Coverage follows responding VO services, advertised capabilities, release rights and supplied query bounds. Nonregistered holdings, unsupported services and proprietary data can be absent.",
            "Tile edges can include archive footprints requiring further intersection checks. Archive pointings and overlaps do not localize a star.",
            "The default catalogue search selects registered Simple Cone Search holdings by planet-related metadata terms. --all-cone-catalogues enumerates all registered standard cone interfaces. Catalogue rows have product type measurements and no standard epoch filter. Undated rows require inspection for a requested date range.",
            "Each packet is an observation assignment. Source identification, false-positive checks and independent validation require separate measurements.",
        ],
    }
    write_json(out / "manifest.json", result)
    return result


def regional_archives(target, cache, *, archive_pass=1, **options):
    import vo_conesearch
    import vo_dal
    import vo_registry

    cap, workers = options["max_services"], options["concurrency"]
    all_catalogues = options.pop("all_cone_catalogues", False)
    budget = options.get("max_seconds")
    deadline = time.monotonic() + budget if budget is not None else None

    def query(family, module, folder, service_limit, threads):
        kwargs = {
            **options,
            "max_services": service_limit,
            "concurrency": threads,
            "include_observations": False,
        }
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {
                    "status": "partial",
                    "registry": {
                        "status": "pending",
                        "error": "Cell time budget reached before this family ran.",
                    },
                    "services": [],
                }, ()
            kwargs["max_seconds"] = remaining
        if family != "tap":
            kwargs.pop("expand_datalinks", None)
        if family == "catalog":
            if all_catalogues:
                kwargs["terms"] = ["*"]
            for name in ("service_urls", "start_mjd", "end_mjd", "product_types"):
                kwargs.pop(name, None)
        try:
            report = module.gather_observations(target, folder, **kwargs)
            return report, module.iter_observations(report)
        except (OSError, RuntimeError, ValueError) as exc:
            return {
                "status": "partial",
                "registry": {"status": "unavailable", "error": str(exc)},
                "services": [],
            }, ()

    if options.get("service_urls"):
        report, rows = query("tap", vo_registry, cache, cap, workers)
        return {**report, "observations": rows}
    if cap is None:
        cap = DEFAULT_REGIONAL_SERVICE_LIMIT

    families = [
        ("tap", vo_registry, cache),
        ("image_spectrum", vo_dal, cache / "image-spectrum"),
        ("catalog", vo_conesearch, cache / "catalog"),
    ]
    pairs = {}
    types = options.get("product_types")
    if types and "measurements" not in types:
        families.pop()
        pairs["catalog"] = (
            {
                "status": "complete",
                "registry": {"status": "excluded_type"},
                "scope": {
                    "reason": "Cone Search catalogue entries have product type measurements."
                },
                "services": [],
            },
            (),
        )
    count = len(families)
    offset = (archive_pass - 1) % count
    families = families[offset:] + families[:offset]
    with ThreadPoolExecutor(max_workers=min(workers, count)) as pool:
        futures = {}
        for i, (name, mod, folder) in enumerate(families):
            limit = cap // count + int(i < cap % count)
            threads = max(1, workers // count + int(i < workers % count))
            futures[name] = pool.submit(query, name, mod, folder, limit, threads)
        for name, future in futures.items():
            pairs[name] = future.result()
    details = {}
    services = []
    for family, (report, _) in pairs.items():
        states = Counter(s["status"] for s in report["services"])
        coverage = report["status"]
        if coverage == "complete" and any(
            s.get("truncated")
            or s["status"] not in ("complete", "outside_footprint", "excluded_type")
            for s in report["services"]
        ):
            coverage = "partial"
        details[family] = {
            **report["registry"],
            "coverage_status": coverage,
            "service_counts": dict(states),
            "observation_count": report.get("observation_count", 0),
        }
        services.extend({**s, "archive_family": family} for s in report["services"])
    return {
        "archive_pass": archive_pass,
        "status": "complete"
        if all(d["coverage_status"] == "complete" for d in details.values())
        else "partial",
        "registry": {
            "status": "complete"
            if all(
                d["status"] in ("complete", "explicit", "excluded_type")
                for d in details.values()
            )
            else "partial",
            "families": details,
        },
        "services": services,
        "scope": {name: r.get("scope") for name, (r, _) in pairs.items()},
        "observations": itertools.chain.from_iterable(
            rows for _, rows in pairs.values()
        ),
    }


def scan(args, gather=None):
    federated = gather is None and not args.service
    if gather is None:
        gather = regional_archives
    types = sorted({x.strip().lower() for x in args.types.split(",") if x.strip()})
    if set(types) - TYPES:
        raise ValueError(
            "Unknown ObsCore product type: " + str(sorted(set(types) - TYPES))
        )
    if not (
        0 <= args.ra < 360
        and -90 <= args.dec <= 90
        and 0 < args.radius <= 180
        and 0.05 <= args.tile_radius <= 180
    ):
        raise ValueError(
            "Require 0 <= RA < 360, -90 <= Dec <= 90, 0 < radius <= 180 and 0.05 <= tile radius <= 180 degrees"
        )
    if any(v is not None and not math.isfinite(v) for v in (args.start, args.end)) or (
        args.start is not None and args.end is not None and args.start > args.end
    ):
        raise ValueError(
            "Time window needs finite MJD endpoints in chronological order"
        )
    scope = {
        "ra": args.ra,
        "dec": args.dec,
        "radius": args.radius,
        "tile_radius": args.tile_radius,
        "start_mjd": args.start,
        "end_mjd": args.end,
        "product_types": types,
        "service_urls": sorted(set(args.service or [])),
        "coordinate_frame": "ICRS",
        "spatial_unit": "deg",
        "expand_datalinks": args.expand_datalinks,
    }
    if getattr(args, "field_geometry", None):
        scope["field_geometry"] = args.field_geometry
    if getattr(args, "all_cone_catalogues", False):
        if args.service:
            raise ValueError(
                "--all-cone-catalogues requires a registry search; --service selects explicit TAP endpoints."
            )
        scope["catalog_selection"] = "all_registered"
    budget = {
        k: getattr(args, k)
        for k in (
            "max_cells",
            "max_seconds_per_cell",
            "max_services",
            "max_rows_per_service",
            "page_size",
            "concurrency",
            "timeout",
            "expand_datalinks",
        )
    }
    if federated and budget["max_services"] is None:
        budget["max_services"] = DEFAULT_REGIONAL_SERVICE_LIMIT
    out = Path(args.out)
    layout = rings(args.radius, args.tile_radius)
    total = sum(r[1] for r in layout)
    with contextlib.closing(database(out)) as db:
        previous = db.execute("SELECT value FROM config WHERE key='scope'").fetchone()
        if previous and json.loads(previous[0]) != scope:
            raise ValueError(
                "Existing scan has different sky/time/products/services; use a separate --out directory"
            )
        with db:
            db.execute(
                "INSERT OR IGNORE INTO config VALUES('scope',?)", (jsonstr(scope),)
            )
        # Re-open old snapshots when a discovery interface is added to the default scope.
        outdated = set()
        if federated:
            missing = " OR ".join(
                f"json_type(payload,'$.registry.families.{name}') IS NULL"
                for name in REGIONAL_FAMILIES
            )
            with db:
                outdated = {
                    idx
                    for (idx,) in db.execute("SELECT id FROM cells WHERE " + missing)
                }
                db.execute(
                    "UPDATE cells SET status='partial', payload=json_set(payload,'$.status','partial') "
                    "WHERE status='complete' AND (" + missing + ")"
                )
        passes = dict(
            db.execute(
                "SELECT id, coalesce(json_extract(payload,'$.archive_pass'),0) FROM cells"
            )
        )
        done = dict(db.execute("SELECT id,status FROM cells"))
        done = {n: state for n, state in done.items() if n not in outdated}
        retry_ids = set()
        if args.retry_partial:
            retry_ids = {
                n
                for (n,) in db.execute(
                    "SELECT id FROM cells WHERE status != 'complete' ORDER BY json_extract(payload, '$.queried_at'),id LIMIT ?",
                    (args.max_cells,),
                )
            }
        done_now = 0
        for cell in cells(args.ra, args.dec, layout):
            if cell[0] in done and (
                done[cell[0]] == "complete" or cell[0] not in retry_ids
            ):
                continue
            if done_now >= args.max_cells:
                break
            target = {
                "ra": cell[1],
                "dec": cell[2],
                "id": f"sky-{cell[0]}",
                "name": "sky region",
            }
            try:
                raw = gather(
                    target,
                    out / "vo-cache",
                    radius_arcsec=cell[3] * 3600,
                    max_services=budget["max_services"],
                    max_seconds=args.max_seconds_per_cell,
                    include_observations=True,
                    **(
                        {
                            "archive_pass": passes.get(cell[0], 0) + 1,
                            "all_cone_catalogues": scope.get("catalog_selection")
                            == "all_registered",
                        }
                        if federated
                        else {}
                    ),
                    max_rows_per_service=args.max_rows_per_service,
                    concurrency=args.concurrency,
                    timeout=args.timeout,
                    page_size=args.page_size,
                    expand_datalinks=args.expand_datalinks,
                    start_mjd=args.start,
                    end_mjd=args.end,
                    product_types=types or None,
                    service_urls=scope["service_urls"] or None,
                )
            except (OSError, ValueError, RuntimeError) as exc:
                raw = {
                    "status": "partial",
                    "error": str(exc),
                    "registry": {"status": "unavailable"},
                }
            with db:
                record_cell(db, scope, cell, raw)
            done_now += 1
        return export(db, out, scope, total, budget)


def get_packet(out, key):
    if not (out / "scan.sqlite").is_file():
        raise ValueError("No regional scan at --out")
    with contextlib.closing(sqlite3.connect(out / "scan.sqlite")) as db:
        result = db.execute(
            "SELECT payload FROM records WHERE id=? AND EXISTS(SELECT 1 FROM sightings WHERE product=?)",
            (key, key),
        ).fetchone()
    if not result:
        raise ValueError("Unknown observation packet: " + key)
    return json.loads(result[0])


def public_url(url):
    parts = urlsplit(url)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        raise ValueError("Original product needs an anonymous public HTTP(S) URL")
    host = parts.hostname.rstrip(".").lower()
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if (
        literal is not None
        and not literal.is_global
        or host == "localhost"
        or host.endswith((".localhost", ".local", ".internal"))
        or (literal is None and "." not in host)
    ):
        raise ValueError("Original product is outside public address space")
    # A configured network proxy resolves the archive name remotely; local DNS
    # is intentionally absent on some scientific batch workers.
    if getproxies().get(parts.scheme) and not proxy_bypass(host):
        return url
    addresses = socket.getaddrinfo(
        parts.hostname,
        parts.port or (443 if parts.scheme == "https" else 80),
        type=socket.SOCK_STREAM,
    )
    if not addresses or any(
        not ipaddress.ip_address(addr[4][0]).is_global for addr in addresses
    ):
        raise ValueError("Original product resolved outside public address space")
    return url


class PublicRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return super().redirect_request(
            request, fp, code, msg, headers, public_url(newurl)
        )


def receive(link, path, byte_limit, timeout, opener=None):
    url = link["url"]
    if opener is None:
        public_url(url)
        opener = build_opener(PublicRedirect()).open
    req = Request(
        url,
        headers={
            "User-Agent": "Open-Exoplanet-Agents/sky-observations/1",
            "Accept-Encoding": "identity",
        },
    )
    with opener(req, timeout=timeout) as response:
        mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        length = response.headers.get("Content-Length")
        if length and int(length) > byte_limit:
            raise ValueError("Product exceeds --max-bytes")
        total = 0
        digest = hashlib.sha256()
        prefix = b""
        with atomic(path, binary=True) as fp:
            while True:
                chunk = response.read(min(1024 * 1024, byte_limit - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > byte_limit:
                    raise ValueError("Product exceeds --max-bytes")
                if len(prefix) < 1024:
                    prefix = (prefix + chunk)[:1024]
                fp.write(chunk)
                digest.update(chunk)
            if not total or (length and total != int(length)):
                raise ValueError("Empty or incomplete archive response")
            stripped = prefix.lstrip().lower()
            if mime in ("text/html", "application/xhtml+xml") or stripped.startswith(
                (b"<html", b"<!doctype html")
            ):
                raise ValueError(
                    "Archive returned a webpage instead of the original data"
                )
            if (
                b"query_status" in stripped
                and b'"error"' in stripped
                or stripped.startswith((b'{"error"', b"<!doctype error", b"<error"))
            ):
                raise ValueError("Archive returned an error document")
            fmt = str(link.get("format") or mime).lower()
            magic = (
                "fits"
                if prefix.startswith((b"SIMPLE  =", b"XTENSION="))
                else "gzip"
                if prefix.startswith(b"\x1f\x8b")
                else "zip"
                if prefix.startswith(b"PK\x03\x04")
                else "unclassified"
            )
            if "fits" in fmt and magic not in ("fits", "gzip", "zip"):
                raise ValueError(
                    "Reported FITS product does not have FITS or compressed-file magic"
                )
    return {
        "url": url,
        "retrieved_at": utc(),
        "effective_url": response.geturl(),
        "response_mime": mime,
        "declared_format": link.get("format"),
        "bytes": total,
        "sha256": digest.hexdigest(),
        "container_signature": magic,
    }


def stage(args, opener=None):
    out = Path(args.out)
    p = get_packet(out, args.packet)
    links = p["original_products"]
    if not 0 <= args.link < len(links):
        raise ValueError(
            "Packet does not have the requested original direct link. Inspect archive_row and data_links for service-based access."
        )
    job = out / "staged" / p["packet_id"]
    job.mkdir(parents=True, exist_ok=True)
    # Each representation gets its own directory; staged selections do not overwrite other links.
    suffix = stable_id([links[args.link]["url"]])
    job = job / suffix
    job.mkdir(parents=True, exist_ok=True)
    receipt = receive(
        links[args.link], job / "product.bin", args.max_bytes, args.timeout, opener
    )
    result = {
        "schema": PROFILE,
        "packet_id": p["packet_id"],
        "receipt": receipt,
        "local_product": "product.bin",
        "archive_services": p["archive_services"],
        "archive_row": p["archive_row"],
        "assignment": p["assignment"],
        "status": "downloaded_for_analysis",
        "scientific_result": None,
    }
    write_json(job / "evidence.json", result)
    return {
        "evidence_file": str(job / "evidence.json"),
        "packet_id": p["packet_id"],
        "bytes": receipt["bytes"],
        "sha256": receipt["sha256"],
        "status": result["status"],
    }


def verified_receipt(path, evidence):
    product = path.parent / "product.bin"
    recorded = evidence.get("receipt") or {}
    if not product.exists() or product.stat().st_size != recorded.get("bytes"):
        return False
    with product.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest() == recorded.get("sha256")


def validate_measurements(out, path):
    measurements = []
    ids = set()
    receipts = {}
    with Path(path).open() as fp:
        for line in fp:
            if not line.strip():
                continue
            m = json.loads(line)
            if len(measurements) >= 2000:
                raise ValueError(
                    "Associate accepts at most 2000 localized measurements per region job"
                )
            key = m.get("packet_id", "")
            if key not in receipts:
                p = get_packet(out, key)
                receipts[key] = {}
                for name in (out / "staged" / key).glob("*/evidence.json"):
                    ev = json.loads(name.read_text())
                    if ev.get("packet_id") == key and verified_receipt(name, ev):
                        receipts[key][ev["receipt"]["sha256"]] = p
            sha = m.get("product_sha256")
            if sha not in receipts[key]:
                raise ValueError(
                    "Measurement lacks matching local staged product receipt"
                )
            mid = m.get("measurement_id")
            if not isinstance(mid, str) or not mid or mid in ids:
                raise ValueError("Each measurement needs a unique measurement_id")
            if (
                m.get("position_kind") != "measured_source"
                or m.get("frame") != "ICRS"
                or not m.get("localization_method")
            ):
                raise ValueError(
                    "Require measured_source ICRS coordinates and a localization_method from extracted data"
                )
            a, d, s, e = (
                number(m.get(k))
                for k in ("ra", "dec", "sigma_pos_arcsec", "position_epoch_mjd")
            )
            if (
                None in (a, d, s, e)
                or not 0 <= a < 360
                or not -90 <= d <= 90
                or not 0 < s <= 60
            ):
                raise ValueError(
                    "Require finite sky coordinates, uncertainty (0,60] arcsec and astrometric epoch in MJD"
                )
            pm = [
                number(m.get(k))
                for k in ("pm_ra_cosdec_mas_yr", "pm_dec_mas_yr", "pm_sigma_mas_yr")
            ]
            if any(x is not None for x in pm) and (None in pm or pm[-1] < 0):
                raise ValueError(
                    "Supply both proper-motion components and a nonnegative propagated proper-motion uncertainty"
                )
            ids.add(mid)
            measurements.append((m, receipts[key][sha], (a, d, s, e, pm)))
    return measurements


def propagate(ast, epoch):
    a, d, s, e, pm = ast
    years = (epoch - e) / 365.25
    if not years or pm[0] is None:
        return a, d, s
    angle = math.atan2(pm[0], pm[1])
    rad = math.radians(math.hypot(pm[0], pm[1]) * years / 3600000)
    a, d = offset(a, d, rad, angle)
    return a, d, math.hypot(s, abs(years) * pm[2] / 1000)


def signal_agreement(left, right):
    """Check uncertainties, not a harmonic's numerical proximity alone."""

    def timing(m):
        if m.get("time_standard") != "BJD_TDB":
            return None
        result = [
            number(m.get(k))
            for k in (
                "period_days",
                "period_sigma_days",
                "epoch_bjd_tdb",
                "epoch_sigma_days",
            )
        ]
        if None in result or min(result) <= 0:
            return None
        return result

    u, v = timing(left), timing(right)
    if u is None or v is None:
        return "missing_comparable_ephemerides"
    p, sp, t, st = u
    q, sq, h, sh = v
    if abs(p - q) > 3 * math.hypot(sp, sq):
        ratio = max(p, q) / min(p, q)
        return (
            "possible_period_alias"
            if any(abs(ratio - r) / r < 0.01 for r in (1.5, 2, 3, 4, 5))
            else "periods_disagree"
        )
    n = round((h - t) / p)
    limit = 3 * math.hypot(math.hypot(st, sh), n * sp)
    if limit >= p / 4 or max(sp, sq) * 3 >= min(p, q) * 0.05:
        return "ephemerides_insufficiently_precise"
    return (
        "period_and_phase_consistent"
        if abs(h - t - n * p) <= limit
        else "epochs_disagree"
    )


def associate(args):
    out = Path(args.out)
    rows = validate_measurements(out, args.measurements)
    links = []
    counts = Counter()
    exclusions = Counter()
    for i, (left, p1, a) in enumerate(rows):
        for right, p2, b in rows[i + 1 :]:
            if (
                p1["packet_id"] == p2["packet_id"]
                or left["product_sha256"] == right["product_sha256"]
            ):
                continue
            # Compare at the epoch of the source without a measured proper motion where possible.
            # A coordinate match spanning dates with no measured motion remains a review lead.
            epoch = a[3] if a[4][0] is None else b[3]
            ra1, dec1, s1 = propagate(a, epoch)
            ra2, dec2, s2 = propagate(b, epoch)
            sep = separation(ra1, dec1, ra2, dec2) * 3600
            limit = min(
                args.max_separation_arcsec,
                3 * math.hypot(s1, s2, args.systematic_arcsec),
            )
            if sep > limit:
                exclusions["outside_position_tolerance"] += 1
                continue
            epochs_resolved = (
                abs(a[3] - b[3]) <= 1 or a[4][0] is not None or b[4][0] is not None
            )
            aid, bid = left["measurement_id"], right["measurement_id"]
            counts[(aid, p2["packet_id"])] += 1
            counts[(bid, p1["packet_id"])] += 1
            facilities = [
                str(
                    p["archive_row"].get("facility")
                    or p["archive_row"].get("facility_name")
                    or ""
                )
                .strip()
                .casefold()
                for p in (p1, p2)
            ]
            if len(links) >= 30000:
                raise ValueError(
                    "Over 30,000 positional possibilities. Use smaller spatial regions or improve localization before attempting association."
                )
            links.append(
                {
                    "measurements": [aid, bid],
                    "packet_ids": [p1["packet_id"], p2["packet_id"]],
                    "product_sha256": [left["product_sha256"], right["product_sha256"]],
                    "separation_arcsec": sep,
                    "comparison_epoch_mjd": epoch,
                    "tolerance_arcsec": limit,
                    "epoch_motion_checked": epochs_resolved,
                    "distinct_facilities": bool(
                        all(facilities) and facilities[0] != facilities[1]
                    ),
                    "archive_services": [
                        p1["archive_services"],
                        p2["archive_services"],
                    ],
                    "ephemeris_agreement": signal_agreement(left, right),
                    "followup_tasks": sorted(
                        set(p1["assignment"]["steps"] + p2["assignment"]["steps"])
                    ),
                }
            )
    for link in links:
        a, b = link["measurements"]
        x, y = link["packet_ids"]
        link["localization_status"] = (
            "ambiguous_within_supplied_sources"
            if counts[(a, y)] > 1 or counts[(b, x)] > 1
            else "astrometric_motion_unresolved"
            if not link["epoch_motion_checked"]
            else "unique_positional_association_within_supplied_sources"
        )
        link["signal_status"] = (
            "independent_measurement_review"
            if link["localization_status"].startswith("unique")
            and link["ephemeris_agreement"] == "period_and_phase_consistent"
            and link["distinct_facilities"]
            else "requires_further_evidence"
        )
    report = {
        "schema": PROFILE,
        "measurements_file": str(args.measurements),
        "measurements": len(rows),
        "pairs": links,
        "exclusions": dict(exclusions),
        "created_at": utc(),
        "limits": [
            "The supplied source list bounds the crowding test. Inspect field neighbors, extraction and sky motion independently.",
            "Separate product hashes or VO services can describe common photons or data reductions. Verify exposure provenance, independence, activity, eclipses and catalog associations before interpreting a shared signal.",
        ],
        "planet_confirmations": 0,
    }
    destination = Path(args.report) if args.report else out / "associations.json"
    write_json(destination, report)
    return {
        "report": str(destination),
        "measurements": len(rows),
        "positional_pairs": len(links),
        "planet_confirmations": 0,
    }


def ledger_url(value):
    if not isinstance(value, str) or len(value) > 4000:
        return None
    try:
        u = urlsplit(value)
        if (
            u.scheme in ("http", "https")
            and u.hostname
            and "." in u.hostname
            and not u.username
            and not u.password
        ):
            return value
    except ValueError:
        pass
    return None


def archive_record_url(row):
    from urllib.parse import urlencode

    if row.get("protocol") in ("sia1", "sia2", "ssa", "scs") or row.get(
        "catalog_ivoid"
    ):
        return ledger_url(row.get("query_url")) or ledger_url(row.get("service_url"))
    service = ledger_url(row.get("service_url"))
    if not service:
        return None
    for column in ("obs_publisher_did", "obs_id"):
        value = row.get(column)
        if value is not None and str(value):
            escaped = str(value).replace("'", "''")
            params = {
                "REQUEST": "doQuery",
                "LANG": "ADQL",
                "QUERY": f"SELECT * FROM ivoa.obscore WHERE {column}='{escaped}'",
            }
            return ledger_url(service.rstrip("/") + "/sync?" + urlencode(params))
    return None


def ledger_items(out, scope, skipped):
    with (out / "observations.jsonl").open() as handle:
        for line in handle:
            p = json.loads(line)
            r = p["archive_row"]
            origin = ledger_url(r.get("service_url"))
            direct = next(
                (
                    u
                    for link in p["original_products"]
                    if (u := ledger_url(link["url"]))
                ),
                None,
            )
            provenance = archive_record_url(r)
            url = direct or ledger_url(r.get("access_url")) or provenance
            if not url:
                skipped["observation_without_public_archive_record_or_product"] += 1
                continue
            classes = {
                "image": "image",
                "cube": "other",
                "spectrum": "spectrum",
                "timeseries": "other",
                "sed": "other",
                "visibility": "other",
                "event": "other",
                "measurements": "other",
            }
            uncertain = p["region_relation"].endswith("unverified")
            rights = public_rights(r)
            status = (
                "inaccessible"
                if not rights
                else "ambiguous"
                if uncertain
                else "needs_reduction"
            )
            detail = f"Unlocalized archive {p['product_type']}. {p['region_relation']}. Packet {p['packet_id']}. Assignment: {p['assignment']['kind']}. Source locations require extraction. Archive access: {r.get('access_kind', 'unknown')}; reported rights: {p.get('rights_status', 'unknown')}."
            if r.get("catalog_ivoid"):
                detail = f"Catalogue {r['catalog_ivoid']}, row {r.get('source_identifier') or r.get('obs_id')}. {p['region_relation']}. Check the catalogue epoch, units, source match and original observation links. Cone response SHA-256 {r.get('result_votable_sha256') or 'unavailable'}."
            paths = sorted((out / "staged" / p["packet_id"]).glob("*/evidence.json"))
            receipt = None
            for path in paths:
                ev = json.loads(path.read_text())
                if ev["receipt"]["url"] == url and verified_receipt(path, ev):
                    receipt = ev["receipt"]
                    break
            o = {
                "provider": urlsplit(origin or url).netloc[:140],
                "origin_id": str(
                    r.get("asset_id")
                    or r.get("obs_publisher_did")
                    or (r.get("origin_id") if r.get("catalog_ivoid") else None)
                    or p["packet_id"]
                )[:512],
                "url": url,
                "classification": "catalog"
                if r.get("catalog_ivoid")
                else classes.get(p["product_type"], "other"),
                "status": status,
                "identity": {
                    "basis": "unresolved" if uncertain else "field",
                    "value": f"Archive {p['region_relation']} for ICRS cone centered on RA {scope['ra']} Dec {scope['dec']} radius {scope['radius']} deg.",
                },
                "note": detail,
            }
            if receipt:
                o["sha256"] = receipt["sha256"]
                o["note"] += (
                    " Original representation retrieved and hashed; no signal measurement has been made."
                )
            if provenance or origin:
                o["provenance_url"] = provenance or origin
            if r.get("instrument") or r.get("instrument_name"):
                o["instrument"] = str(r.get("instrument") or r["instrument_name"])[:160]
            lo, hi = p["time_mjd"]["start"], p["time_mjd"]["end"]
            if (
                (lo is None or -1000000 <= lo <= 10000000)
                and (hi is None or -1000000 <= hi <= 10000000)
                and (lo is None or hi is None or lo <= hi)
            ):
                o.update(start_mjd=lo, end_mjd=hi)
                if lo is not None or hi is not None:
                    o["time_scale"] = "Archive MJD; time scale unverified"
            yield "records", o
    with (out / "source-status.jsonl").open() as handle:
        for line in handle:
            c = json.loads(line)
            for s in c["services"]:
                service = ledger_url(s.get("service_url"))
                url = (
                    ledger_url(s.get("last_query"))
                    or ledger_url(s.get("query_url"))
                    or service
                )
                if not url:
                    skipped["provider_without_public_archive_url"] += 1
                    continue
                state = s.get("status")
                query_status = {
                    "complete": "complete",
                    "partial": "partial",
                    "unavailable": "failed",
                    "unsupported": "partial",
                    "outside_footprint": "not_queried",
                    "excluded_type": "not_queried",
                    "restricted": "failed",
                    "pending": "not_queried",
                }.get(state, "partial")
                detail = f"VO sky cell {c['cell']} at ICRS RA {c['center_ra_deg']}, Dec {c['center_dec_deg']}, radius {c['radius_deg']} degrees; spatial mode {s.get('spatial_coverage', 'archive declared')}. MJD limits {scope['start_mjd']} to {scope['end_mjd']}; product types {scope['product_types'] or 'all'}. Service status {state}. {s.get('error') or ''}"
                if s.get("archive_family") == "catalog":
                    detail += " Simple Cone Search applied a sky-position filter. Catalogue entries use product type measurements. Epochs require inspection of individual entries."
                attempt = number(s.get("last_attempt")) or number(s.get("checked_at"))
                if scope.get("field_geometry"):
                    detail += f" Enclosing query for {scope['field_geometry']['field_id']}; edge matches require detector footprint verification."
                yield (
                    "providers",
                    {
                        "provider": urlsplit(service or url).netloc[:140],
                        "query_url": url,
                        "status": query_status,
                        "checked_at": datetime.fromtimestamp(attempt, UTC).isoformat()
                        if attempt is not None
                        else c["queried_at"],
                        "row_count": s.get("rows") or 0,
                        "detail": detail[:2400],
                    },
                )


def ledger_plan(out, scope):
    batch = {"records": [], "providers": []}
    size = n = 0
    totals = Counter()
    skipped = Counter()
    digest = hashlib.sha256()
    with tempfile.NamedTemporaryFile(
        prefix="sky-sync-", dir=out, mode="w", delete=False
    ) as fp:
        temp = Path(fp.name)
        try:

            def flush():
                data = jsonstr(batch) + "\n"
                fp.write(data)
                digest.update(data.encode())

            for group, item in ledger_items(out, scope, skipped):
                cost = len(jsonstr(item).encode()) + 1
                if n and (n >= 65 or size + cost > 55000):
                    flush()
                    batch = {"records": [], "providers": []}
                    n = size = 0
                batch[group].append(item)
                size += cost
                n += 1
                totals[group] += 1
            if n:
                flush()
            run = "region-v2-" + digest.hexdigest()[:32]
            fp.flush()
            destination = out / (run + ".jsonl")
            temp.replace(destination)
        finally:
            temp.unlink(missing_ok=True)
    return run, destination, dict(totals), dict(skipped)


def project(position, centre):
    a, d = map(math.radians, position)
    b, e = map(math.radians, centre)
    divisor = math.sin(d) * math.sin(e) + math.cos(d) * math.cos(e) * math.cos(a - b)
    if divisor <= 0.01:
        return None
    return math.cos(d) * math.sin(a - b) / divisor, (
        math.sin(d) * math.cos(e) - math.cos(d) * math.sin(e) * math.cos(a - b)
    ) / divisor


def inside(point, polygon):
    x, y = point
    yes = False
    for i, (a, b) in enumerate(polygon):
        c, d = polygon[i - 1]
        if (b > y) != (d > y) and x < (c - a) * (y - b) / (d - b) + a:
            yes = not yes
    return yes


def tile_overlap(row, geometry):
    centre = geometry["center_icrs_deg"]
    a = number(row.get("s_ra", row.get("ra")))
    d = number(row.get("s_dec", row.get("dec")))
    if a is not None and d is not None:
        projected = project((a, d), centre)
        if projected and inside(projected, geometry["boundary_tangent_plane"]):
            return "observation_center_inside_tile"
    shape = str(row.get("s_region") or "").replace(",", " ").split()
    if not shape:
        return "tile_overlap_unverified"
    name = shape.pop(0).upper()
    if shape and shape[0].upper() == "ICRS":
        shape.pop(0)
    if not shape or len(shape) > 8192 or any(number(v) is None for v in shape):
        return "tile_overlap_unverified"
    values = list(map(float, shape))
    if (
        name == "CIRCLE"
        and len(values) == 3
        and 0 <= values[2] <= 180
        and any(
            separation(*pos, *values[:2]) <= values[2]
            for pos in [centre, *geometry["boundary_icrs_deg"]]
        )
    ):
        return "published_footprint_intersects_tile"
    if name == "POLYGON" and len(values) >= 6 and len(values) % 2 == 0:
        polygon = [project((v, w), centre) for v, w in zip(values[::2], values[1::2])]
        if all(p is not None for p in polygon):
            tile = geometry["boundary_tangent_plane"]
            if any(inside(v, polygon) for v in [(0, 0), *tile]) or any(
                inside(v, tile) for v in polygon
            ):
                return "published_footprint_intersects_tile"
            # A narrow exposure can cross the field without containing its
            # sampled boundary vertices. Keep it for footprint reconstruction.
    return "tile_overlap_unverified"


@functools.lru_cache(maxsize=32)
def field_wcs(field_id):
    import importlib.util

    script = Path(__file__).with_name("field-search.py")
    spec = importlib.util.spec_from_file_location("atlas_region_field_geometry", script)
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    return worker.field_definition(script.with_name("field-index.json"), field_id)


@functools.lru_cache(maxsize=32)
def tile_geometry(field_id):
    import numpy as np

    det, wcs, (left, bottom, core), _ = field_wcs(field_id)
    axes = np.arange(int(core) + 1)
    xx, yy = np.meshgrid(left + axes, bottom + axes)
    keys = np.column_stack((xx.ravel(), yy.ravel()))
    grid = np.asarray(wcs.all_pix2world(keys, 1), float).reshape(
        len(axes), len(axes), 2
    )
    center = np.asarray(
        wcs.all_pix2world([[left + core / 2, bottom + core / 2]], 1), float
    )[0]
    if not np.all(np.isfinite(grid)) or not np.all(np.isfinite(center)):
        raise ValueError("Field WCS could not bound the entire detector tile")

    def arc(u, v):
        a, d = np.moveaxis(np.deg2rad(u), -1, 0)
        b, e = np.moveaxis(np.deg2rad(v), -1, 0)
        h = np.sin((d - e) / 2) ** 2 + np.cos(d) * np.cos(e) * np.sin((a - b) / 2) ** 2
        return np.rad2deg(2 * np.arcsin(np.sqrt(np.clip(h, 0, 1))))

    edge_step = max(
        float(np.max(arc(grid[1:, :], grid[:-1, :]))),
        float(np.max(arc(grid[:, 1:], grid[:, :-1]))),
    )
    maximum = float(np.max(arc(grid, center)))
    extent = maximum + 2 * edge_step
    if not 0 < extent < 5:
        raise ValueError("Unusable angular bounds from field geometry")
    # A two-pixel angular margin encloses the grid at its sampled resolution.
    # Downsample the outline only for source-intersection triage, keeping all
    # detector rows and columns in the actual bounding-radius calculation.
    step = 4
    ij = list(range(0, int(core), step))
    edge = (
        [grid[0, i] for i in ij]
        + [grid[i, -1] for i in ij]
        + [grid[-1, -1 - i] for i in ij]
        + [grid[-1 - i, 0] for i in ij]
    )
    outline = [[round(float(v), 10) for v in pos] for pos in edge]
    centre = [round(float(v), 10) for v in center]
    model = (
        "published_MAST_detector_polygon_interpolation"
        if det.get("geometry") == "mast_polygon"
        else "reference_FFI_TAN_SIP_WCS"
    )
    return {
        "field_id": field_id,
        "model": model,
        "reference_ffi": det.get("reference_ffi"),
        "center_icrs_deg": centre,
        "detector_bounds_1based_pixel_edges": [
            float(left),
            float(bottom),
            float(left + core),
            float(bottom + core),
        ],
        "angular_radius_deg": extent,
        "max_sample_radius_deg": maximum,
        "angular_padding_deg": 2 * edge_step,
        "grid_spacing_pixels": 1,
        "sampled_grid_locations": len(keys),
        "boundary_sample_spacing_pixels": step,
        "boundary_icrs_deg": outline,
        "boundary_tangent_plane": [list(project(pos, centre)) for pos in outline],
        "geometry_limit": "The enclosing query covers the sampled detector grid and a two-pixel angular margin. The polygon version follows a published four-corner detector footprint; pointing changes, distortion beyond the model and subpixel boundaries require exposure-level checks.",
    }


def run_dossier_region(
    dossier,
    output_path,
    site,
    lease=None,
    max_services=None,
    *,
    all_cone_catalogues=False,
    _gather=None,
    _desk=None,
):
    """Query a dossier's full declared geometric scope. An owned lease enables ledger writes.

    output_path is the directory receiving manifest.json, observation packets,
    source statuses, checkpoints and the method summary (region-run.json).
    No lease selects local discovery only. A repeat invocation advances the
    same scan; once all cells were visited it retries incomplete providers.
    """
    d = dossier.get("dossier", dossier)
    t = d.get("target", d)
    kind = t.get("kind")
    a, b = number(t.get("ra")), number(t.get("dec"))
    if a is None or b is None or not t.get("id"):
        raise ValueError("Region dossier needs a target id and ICRS coordinates")
    geometry = None
    if kind == "sky_region":
        radius = number(t.get("radius_deg"))
        if radius is None or not 0 < radius <= 180:
            raise ValueError(
                "A sky_region dossier must have a positive radius_deg <= 180"
            )
    elif kind == "blind_field":
        geometry = tile_geometry(t["id"])
        if separation(a, b, *geometry["center_icrs_deg"]) > 0.0001:
            raise ValueError("Dossier center differs from the published field geometry")
        a, b = geometry["center_icrs_deg"]
        radius = geometry["angular_radius_deg"]
    else:
        raise ValueError("Regional work requires a sky_region or blind_field dossier")
    out = Path(output_path)
    argv = [
        "scan",
        "--out",
        str(out),
        "--ra",
        str(a),
        "--dec",
        str(b),
        "--radius",
        str(radius),
    ]
    if max_services is not None:
        argv += ["--max-services", str(max_services)]
    if all_cone_catalogues:
        argv.append("--all-cone-catalogues")
    prev = out / "manifest.json"
    if prev.exists() and json.loads(prev.read_text()).get("unvisited_cells") == 0:
        argv += ["--retry-partial"]
    opts = parse(argv)
    opts.field_geometry = geometry
    manifest = scan(opts, _gather)
    scoped = out / "region-dossier.json"
    write_json(scoped, {"target": t})
    result = {
        "schema": PROFILE,
        "target": t["id"],
        "target_kind": kind,
        "output_path": str(out),
        "status": manifest["status"],
        "scope": manifest["scope"],
        "observations": manifest["unique_observation_packets"],
        "planned_cells": manifest["planned_cells"],
        "visited_cells": manifest["visited_cells"],
        "complete_cells": manifest["complete_cells"],
        "partial_cells": manifest["partial_cells"],
        "unvisited_cells": manifest["unvisited_cells"],
        "source_status_file": str(out / "source-status.jsonl"),
        "packet_file": str(out / "observations.jsonl"),
        "ledger": None,
        "analyzed": False,
    }
    if lease:
        result["ledger"] = sync(
            parse(
                [
                    "sync",
                    "--out",
                    str(out),
                    "--site",
                    site,
                    "--target",
                    t["id"],
                    "--lease",
                    lease,
                    "--dossier",
                    str(scoped),
                ]
            ),
            _desk,
        )
    write_json(out / "region-run.json", result)
    return result


def field_check(t, scope):
    kind = t.get("kind")
    if kind not in ("sky_region", "blind_field"):
        raise ValueError("The leased target must be a sky_region or a blind_field")
    a, d = number(t.get("ra")), number(t.get("dec"))
    if a is None or d is None:
        raise ValueError("Leased field has no sky coordinates")
    dz = separation(a, d, scope["ra"], scope["dec"])
    if kind == "sky_region":
        r = number(t.get("radius_deg"))
        if r is None or dz + scope["radius"] > r + 1e-6:
            raise ValueError("Scan extends outside the leased sky region")
        return
    # For published TESS tiles, compare the scan boundary with the detector
    # tile's WCS. No host localization is inferred from this geometric test.
    if scope.get("field_geometry"):
        published = tile_geometry(t["id"])
        if (
            published["field_id"] != scope["field_geometry"].get("field_id")
            or dz > 0.0001
            or abs(published["angular_radius_deg"] - scope["radius"]) > 1e-7
            or stable_id(published) != stable_id(scope["field_geometry"])
        ):
            raise ValueError("Enclosing cone differs from the published tile geometry")
        return
    _, wcs, (left, bottom, core), _ = field_wcs(t["id"])
    boundary = [(scope["ra"], scope["dec"])] + [
        offset(
            scope["ra"], scope["dec"], math.radians(scope["radius"]), math.tau * j / 360
        )
        for j in range(360)
    ]
    if scope["radius"] >= 90 or any(
        not (left <= x <= left + core and bottom <= y <= bottom + core)
        for x, y in wcs.all_world2pix(boundary, 1)
    ):
        raise ValueError(
            "The requested cone extends outside the existing TESS tile. Import it as a sky region."
        )


def sync(args, call=None):
    out = Path(args.out)
    manifest = json.loads((out / "manifest.json").read_text())
    scope = manifest["scope"]
    run, plan, totals, skipped = ledger_plan(out, scope)
    result = {
        "run_id": run,
        "local_immutable_batches": str(plan),
        "counts": totals,
        "omitted": skipped,
        "status": "prepared_for_sync",
    }
    if args.dry_run or not sum(totals.values()):
        return result
    key = os.getenv("ATLAS_KEY")
    if not key:
        raise ValueError("Set ATLAS_KEY to your existing desk key for sync")
    if call is None:
        from discover import desk as call

    def api(action, payload):
        for attempt in range(3):
            try:
                return call(args.site, key, action, payload)
            except (RuntimeError, OSError) as exc:
                cause = exc.__cause__ or exc
                code = getattr(cause, "code", None)
                if attempt == 2 or not (
                    code in (408, 429, 500, 502, 503, 504)
                    or isinstance(cause, OSError)
                    and code is None
                ):
                    raise
                delay = (
                    getattr(cause, "headers", {}).get("Retry-After", "")
                    if getattr(cause, "headers", None)
                    else ""
                )
                time.sleep(min(60, int(delay)) if str(delay).isdigit() else 2**attempt)

    target = args.target
    if args.import_region:
        remote = api(
            "import_target",
            {
                "kind": "sky_region",
                "ra": scope["ra"],
                "dec": scope["dec"],
                "radius_deg": scope["radius"],
                "name": f"Sky region at {scope['ra']:.6f}, {scope['dec']:+.6f} (radius {scope['radius']:g} deg)",
                "mission": "Multi-archive public sky observations",
            },
        )
        t = remote.get("target") or remote["dossier"]["target"]
        field_check(t, scope)
        target = t["id"]
    if args.lease:
        lease = args.lease
        dossier = (
            json.loads(args.dossier.read_text())
            if args.dossier
            else api("target", {"target": target})
        )
        dossier = dossier.get("dossier", dossier)
    else:
        claim = api("claim", {"target": target, "role": "Catalog check"})
        lease = claim["lease"]
        dossier = claim["dossier"]
    reason = "Regional ledger sync interrupted; rerun the saved observation batches."
    sent = 0
    last_beat = time.monotonic()
    try:
        field_check(dossier["target"], scope)
        if dossier["target"]["id"] != target:
            raise ValueError("Desk returned a different target than requested")
        with plan.open() as packet_file:
            count = sum(1 for _ in packet_file)
        can_finalize = (
            manifest.get("unvisited_cells", 0) == 0 and totals.get("providers", 0) > 0
        )
        with plan.open() as fp:
            for i, line in enumerate(fp):
                if not args.lease and time.monotonic() - last_beat >= 240:
                    api("beat", {"lease": lease})
                    last_beat = time.monotonic()
                batch = json.loads(line)
                api(
                    "observations_batch",
                    dict(
                        batch,
                        lease=lease,
                        target=target,
                        run_id=run,
                        batch_index=i,
                        search_family="world_inventory",
                        final_batch=bool(can_finalize and i + 1 == count),
                    ),
                )
                sent += 1
        reason = f"Regional observation packets and source statuses recorded ({sent} batches)."
        result.update(
            status="synced",
            target_id=target,
            batches_sent=sent,
            public_observation_index=args.site.rstrip("/")
            + "/api/observation_index?target="
            + target,
            public_followup_queue=args.site.rstrip("/")
            + "/api/observation_followups?target="
            + target,
        )
    finally:
        if not args.lease and not args.keep_lease:
            api("release", {"lease": lease, "reason": reason})
    write_json(out / (run + "-sync.json"), result)
    return result


def positive(value):
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("positive integer required")
    return n


def parse(argv):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--out", type=Path, required=True, help="local scan and evidence directory"
    )
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser(
        "scan",
        parents=[common],
        help="query a sky region and export observation packets",
    )
    p.add_argument(
        "--ra", type=float, required=True, help="ICRS right ascension in degrees"
    )
    p.add_argument(
        "--dec", type=float, required=True, help="ICRS declination in degrees"
    )
    p.add_argument(
        "--radius",
        type=float,
        required=True,
        help="region cone radius in degrees, up to 180",
    )
    p.add_argument(
        "--tile-radius",
        type=float,
        default=2.0,
        help="maximum query cone in degrees (default 2)",
    )
    p.add_argument("--start", type=float, help="minimum overlapping MJD")
    p.add_argument("--end", type=float, help="maximum overlapping MJD")
    p.add_argument(
        "--types", default="", help="comma-separated ObsCore types; default all"
    )
    p.add_argument(
        "--service",
        action="append",
        help="query this explicit TAP service instead of the registry; repeatable",
    )
    p.add_argument(
        "--max-cells",
        type=positive,
        default=3,
        help="new cells per invocation (default 3); repeat command to continue",
    )
    p.add_argument(
        "--retry-partial",
        action="store_true",
        help="also revisit partially queried cells; omit to reach unvisited cells first",
    )
    p.add_argument(
        "--max-seconds-per-cell",
        type=positive,
        default=120,
        help="soft acquisition time budget shared among archive families per cell, in seconds; in-flight requests may overrun",
    )
    p.add_argument(
        "--max-services",
        type=positive,
        help="provider cap per cell and pass; default 24 for registry searches",
    )
    p.add_argument(
        "--all-cone-catalogues",
        action="store_true",
        help="Page every registered standard cone catalogue; default planet-related titles and subjects. Use a separate output directory for the broader scope.",
    )
    p.add_argument(
        "--max-rows-per-service",
        type=positive,
        help="optional row cap per provider per cell",
    )
    p.add_argument("--page-size", type=positive, default=250)
    p.add_argument("--concurrency", type=positive, default=6)
    p.add_argument(
        "--timeout",
        type=positive,
        default=20,
        help="timeout per archive request, seconds",
    )
    p.add_argument(
        "--expand-datalinks", action=argparse.BooleanOptionalAction, default=True
    )
    p = sub.add_parser(
        "stage",
        parents=[common],
        help="download one original product and generate a local extraction assignment",
    )
    p.add_argument("--packet", required=True)
    p.add_argument(
        "--link", type=int, default=0, help="original_products index (default 0)"
    )
    p.add_argument("--max-bytes", type=positive, default=128 * 1024 * 1024)
    p.add_argument("--timeout", type=positive, default=45)
    p = sub.add_parser(
        "associate",
        parents=[common],
        help="cross-check externally measured source locations and optional ephemerides",
    )
    p.add_argument(
        "--measurements",
        type=Path,
        required=True,
        help="JSONL: measurement_id, packet_id, product_sha256, position_kind=measured_source, frame=ICRS, localization_method, ra, dec, sigma_pos_arcsec, position_epoch_mjd. Optional: pm_ra_cosdec_mas_yr, pm_dec_mas_yr, pm_sigma_mas_yr; period_days, period_sigma_days, epoch_bjd_tdb, epoch_sigma_days, time_standard=BJD_TDB.",
    )
    p.add_argument("--max-separation-arcsec", type=float, default=2.0)
    p.add_argument(
        "--systematic-arcsec",
        type=float,
        default=0.15,
        help="relative astrometric systematic uncertainty floor",
    )
    p.add_argument("--report", type=Path)
    p = sub.add_parser(
        "sync",
        parents=[common],
        help="import a sky region or claim a matching public field, register archive records and queue specialist reductions",
    )
    p.add_argument(
        "--site",
        default=os.environ.get(
            "ATLAS_SITE", "https://open-exoplanet-agents.astra376.chatgpt.site"
        ),
        help="desk origin; set ATLAS_KEY for writes",
    )
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument(
        "--target", help="existing sky_region or TESS blind_field id covering the scan"
    )
    which.add_argument(
        "--import-region",
        action="store_true",
        help="register the uncatalogued cone as a sky_region",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="prepare immutable batches locally without writing to the desk",
    )
    p.add_argument(
        "--keep-lease",
        action="store_true",
        help="keep your target lease active after this sync",
    )
    p.add_argument(
        "--lease",
        help="append using an already-owned lease; caller manages its heartbeat and release",
    )
    p.add_argument(
        "--dossier",
        type=Path,
        help="existing desk dossier JSON for --lease; otherwise fetch from the desk",
    )
    if argv and argv[0].startswith("-") and argv[0] not in ("--help", "-h"):
        argv = ["scan", *argv]
    args = parser.parse_args(argv)
    if args.command == "sync" and (
        (args.lease and not args.target) or (args.dossier and not args.lease)
    ):
        parser.error("--lease requires --target and --dossier requires --lease")
    if args.command == "associate" and not (
        0 < args.max_separation_arcsec <= 120 and 0 <= args.systematic_arcsec <= 60
    ):
        parser.error("Invalid matching uncertainty or radius")
    return args


def main():
    args = parse(sys.argv[1:])
    try:
        result = {"scan": scan, "stage": stage, "associate": associate, "sync": sync}[
            args.command
        ](args)
        print(json.dumps(result, indent=2, allow_nan=False))
    except (ImportError, OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        sys.exit(f"sky-observations: {exc}")


if __name__ == "__main__":
    main()
