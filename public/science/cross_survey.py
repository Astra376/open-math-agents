"""Compare frozen transit or isolated-event predictions using independent archive photometry.

python science/cross_survey.py --case case.json --cache archive-cache --output check.json
Accepts a single host's /api/anomaly_queue response, or an explicit case bundle.
--inventory freezes a previously discovered, target-matched product selection.
"""

import argparse
import hashlib
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import archive_inventory as archive
import ground_surveys as ground
import history_products as history
import numpy as np
import speckle_imaging
import verify_signals as vet
import vet_windows
from astropy import units as u
from astropy.constants import c
from astropy.coordinates import SkyCoord, get_body_barycentric
from astropy.time import Time

MAX_CLOCKS = 32


def finite(value, title):
    if value is None or not math.isfinite(float(value)):
        raise ValueError(f"Missing or nonfinite {title}")
    return float(value)


def convert_epoch(day, system, target):
    """Convert an absolute native JD; an unresolved KELT time scale stays approximate."""
    day = finite(day, "epoch")
    if not 2_000_000 < day < 3_000_000:
        raise ValueError("Expected an absolute Julian date")
    key = system.upper().replace(" ", "_")
    ra, dec = target["ra"], target["dec"]
    if key == "BJD_TDB":
        return day, 0.0
    if key == "HJD_UTC":
        return float(vet.superwasp_bjd(day, ra, dec)), 2.0
    if key == "ARCHIVE_JD_TT":
        t = Time(day, format="jd", scale="tt").tdb
        direction = SkyCoord(ra * u.deg, dec * u.deg).cartesian
        offset = (
            get_body_barycentric("earth", t, ephemeris="builtin").dot(direction) / c
        ).to_value(u.day)
        return float(t.jd + offset), 2.0
    if key in {"APPROXIMATE_FIELD-CENTER_ARCHIVE_BJD", "ARCHIVE_BJD"}:
        return day, None
    raise ValueError(f"Unsupported clock {system!r}; identify its origin and scale")


@lru_cache(maxsize=4096)
def midnight_offset(native_day, system, ra, dec):
    t = native_day + 0.5
    return convert_epoch(t, system, {"ra": ra, "dec": dec})[0] - t


def transformed(native, clock):
    # The terrestrial light-time correction is smooth on a day scale. At a
    # leap-second boundary interpolation stays within the 2-second allowance.
    day = math.floor(native - 0.5)
    frac = native - 0.5 - day
    method, ra, dec = clock["native_clock"], clock["ra"], clock["dec"]
    return (
        native
        + (1 - frac) * midnight_offset(day, method, ra, dec)
        + frac * midnight_offset(day + 1, method, ra, dec)
    )


def cycles_to_epoch(clock, n):
    if not clock.get("native_period") or n == 0:
        return clock["epoch"] + n * (clock["period"] or 0)
    return transformed(clock["epoch_native"] + n * clock["period"], clock)


def epoch_to_cycles(clock, t):
    if not clock.get("native_period"):
        return (t - clock["epoch"]) / clock["period"]
    native = t
    for _ in range(3):
        native += t - transformed(native, clock)
    return (native - clock["epoch_native"]) / clock["period"]


def read_case(bundle, pair_cycles):
    items = bundle.get("items", [bundle])
    if len(items) > MAX_CLOCKS or not items:
        raise ValueError("Supply one host and up to 32 hypotheses per comparison")
    head = items[0]
    t = bundle.get("target_info", {})
    target = {
        "id": head["target"],
        "name": head["host_name"],
        "ra": finite(head["ra"], "RA"),
        "dec": finite(head["dec"], "Dec"),
        "aliases": t.get("aliases", []),
        "catalog_id": t.get("catalog_id"),
    }
    if not 0 <= target["ra"] < 360 or not -90 <= target["dec"] <= 90:
        raise ValueError("Invalid sky coordinate")
    clocks, training = [], {}

    def add(case_id, kind, day, dur, period, sig_t, sig_p, scale, systematic):
        if period is not None and (period <= 0 or dur / 24 >= period / 2):
            raise ValueError("Invalid period/duration")
        if len(clocks) >= MAX_CLOCKS:
            raise ValueError("Too many clocks; narrow the explicit pair cycle counts")
        clocks.append(
            {
                "id": case_id,
                "kind": kind,
                "epoch": day,
                "period": period,
                "duration_hours": dur,
                "epoch_uncertainty_hours": sig_t,
                "period_uncertainty_days": sig_p,
                "native_clock": scale,
                "conversion_allowance_seconds": systematic,
            }
        )

    for case in items:
        sep = archive.distance(target["ra"], target["dec"], case["ra"], case["dec"])
        if case["target"] != target["id"] or sep is None or sep > 1:
            raise ValueError("Supply cases belonging to the same host")
        e = case.get("evidence") or case
        key = str(case.get("id") or len(clocks) + 1)
        kind = e["kind"]
        scale = e["time_system"]
        epoch, offset = convert_epoch(e["epoch_archive_day"], scale, target)
        duration = finite(e["duration_hours"], "duration")
        if not 0 < duration <= 72:
            raise ValueError("Invalid transit duration")

        def sigma(name, evidence=e):
            value = evidence.get(name)
            if value is None:
                return None
            value = finite(value, name)
            if value < 0:
                raise ValueError("Negative timing uncertainty")
            return value

        st, sp = sigma("epoch_uncertainty_hours"), sigma("period_uncertainty_days")
        if kind in {"periodic", "window_alias"}:
            add(
                key,
                kind,
                epoch,
                duration,
                finite(e["period_days"], "period"),
                st,
                sp,
                scale,
                offset,
            )
            frame = e.get("period_time_system", "native")
            if frame not in ("native", "BJD_TDB"):
                raise ValueError("Unsupported time scale for period")
            clocks[-1].update(period_time_system=frame)
            if frame == "native" and scale in ("HJD_UTC", "archive JD_TT"):
                clocks[-1].update(
                    native_period=True,
                    epoch_native=e["epoch_archive_day"],
                    ra=target["ra"],
                    dec=target["dec"],
                )
        elif kind == "single_event":
            add(key, kind, epoch, duration, None, st, None, scale, offset)
        elif kind == "event_pair":
            epochs = sorted(
                convert_epoch(d, scale, target)[0] for d in e["event_epochs"]
            )
            if len(epochs) != 2 or epochs[0] >= epochs[1]:
                raise ValueError("Two distinct observed epochs required")
            for i, v in enumerate(epochs):
                add(
                    key + f"-observed-{i + 1}",
                    kind,
                    v,
                    duration,
                    None,
                    st,
                    None,
                    scale,
                    offset,
                )
            for n in pair_cycles:
                if not 1 <= n <= 10000:
                    raise ValueError("Pair cycle counts must lie in 1..10000")
                add(
                    key + f"-{n}-cycles",
                    "pair_alias",
                    epochs[0],
                    duration,
                    (epochs[1] - epochs[0]) / n,
                    st,
                    None,
                    scale,
                    offset,
                )
        else:
            raise ValueError("Unsupported anomaly kind")
        for o in case.get("observations") or [case]:
            for item in [o, *o.get("joint_products", [])]:
                if not isinstance(item, dict):
                    raise TypeError("Missing original discovery product receipt")
                url = item.get("data_url") or item.get("url")
                sha = item.get("sha256")
                if url and re.fullmatch("[a-f0-9]{64}", str(sha)):
                    training[(url, sha)] = {
                        "url": url,
                        "sha256": sha,
                        "mission": case["mission"],
                    }
                else:
                    raise ValueError(
                        "Every discovery product needs an archive URL and SHA-256"
                    )
    for p in bundle.get("discovery_products", []):
        if (
            not p.get("mission")
            or not p.get("url")
            or not re.fullmatch("[a-f0-9]{64}", str(p.get("sha256")))
        ):
            raise ValueError("Invalid additional discovery product")
        training[(p["url"], p["sha256"])] = {
            "mission": p["mission"],
            "sha256": p["sha256"],
            "url": p["url"],
        }
    if len({k["id"] for k in clocks}) != len(clocks):
        raise ValueError("Repeated hypothesis ID")
    return target, clocks, list(training.values())


def centers(clock, lo, hi, limit):
    """Materialize at most limit predictions and return the full number requested."""
    e, p = clock["epoch"], clock["period"]
    half = clock["duration_hours"] / 48
    if p is None:
        return ([(0, e)], 1) if lo - half <= e <= hi + half else ([], 0)
    a, b = (
        math.ceil(epoch_to_cycles(clock, lo - half)),
        math.floor(epoch_to_cycles(clock, hi + half)),
    )
    return [
        (n, cycles_to_epoch(clock, n)) for n in range(a, min(b + 1, a + limit))
    ], max(0, b - a + 1)


def uncertainty(clock, cycle):
    scale, st, sp = (
        clock[x]
        for x in (
            "conversion_allowance_seconds",
            "epoch_uncertainty_hours",
            "period_uncertainty_days",
        )
    )
    if scale is None or st is None or (cycle and sp is None):
        return None
    # Sum absolute timing errors to accommodate unknown epoch-period covariance.
    return scale / 3600 + st + abs(cycle) * (sp or 0) * 24


def closest(clock, epoch):
    p = clock["period"]
    n = round(epoch_to_cycles(clock, epoch)) if p else 0
    return n, abs(epoch - cycles_to_epoch(clock, n))


def rivals(clock, epoch, clocks, margin_hours):
    hits = []
    for other in clocks:
        if other is clock:
            continue
        n, delta = closest(other, epoch)
        if delta * 24 <= other["duration_hours"] / 2 + margin_hours + (
            uncertainty(other, n) or 0
        ):
            hits.append(other["id"])
    return hits


def query_wasp(target, radius, timeout):
    s = archive.InventorySource(
        "NASA SuperWASP time series", timeout, archive.request_bytes
    )
    cols = ["sourceid", "tile", "ra", "dec", "hjdstart", "hjdstop", "npts"]
    sql = (
        "SELECT TOP 101 "
        + ",".join(cols)
        + " FROM superwasptimeseries WHERE "
        + vet.bounding_box(target, radius)
    )
    try:
        rows = archive.tap(s, ground.TAP, sql, cols, 100)
    except (ValueError, OSError) as e:
        s.failed(e)
        rows = []
    out = []
    for raw in rows:
        row = {
            **raw,
            **{k: float(raw[k]) for k in ("ra", "dec", "hjdstart", "hjdstop")},
        }
        sep = archive.distance(target["ra"], target["dec"], row["ra"], row["dec"])
        if sep is not None and sep <= radius:
            out.append(
                {
                    "mission": "SuperWASP",
                    "url": ground.wasp_url(row),
                    "row": row,
                    "separation_arcsec": sep,
                }
            )
    return out, s.info


def discover(target, radius, timeout):
    with ThreadPoolExecutor(max_workers=2) as pool:
        flux = pool.submit(archive.discover_products, target, timeout=timeout)
        ground_flux = pool.submit(query_wasp, target, radius, timeout)
        space = flux.result()
        wasp, wsrc = ground_flux.result()
    nearby = space.get("nearby", [])
    rows = [
        {**p, "association": "catalog_identifier"}
        for p in space["products"]
        if p.get("reader_supported")
    ]
    sources = [*space["sources"], wsrc]
    # A ground-survey ID may have no formal TIC cross-reference. Keep the closest
    # positional aperture inspectable but never treat its signal as host attribution.
    if not any(p["mission"] == "TESS" for p in rows):
        choices = sorted(
            (
                x
                for x in nearby
                if str(x["id"]).startswith("TIC ")
                and x.get("separation_arcsec") is not None
                and x["separation_arcsec"] <= radius
            ),
            key=lambda x: x["separation_arcsec"],
        )
        if choices:
            alt = archive.discover_products(
                {**target, "catalog_id": choices[0]["id"]}, timeout=timeout
            )
            sources.extend(alt["sources"])
            for p in alt["products"]:
                if p.get("reader_supported") and p["mission"] == "TESS":
                    rows.append({**p, "association": "aperture_position_only"})
    return {
        "target": target["id"],
        "ra": target["ra"],
        "dec": target["dec"],
        "checked_at": vet.utc(),
        "sources": sources,
        "nearby": nearby,
        "catalog_ids": space.get("catalog_ids", {}),
        "products": [*rows, *wasp],
        "scope": "MAST supported TESS/Kepler/K2 light curves and SuperWASP aperture products. First positional TIC is inspected if no TESS identifier match.",
    }


def envelope(p):
    if p.get("start_bjd_tdb") is not None:
        return float(p["start_bjd_tdb"]), float(p["end_bjd_tdb"])
    if p.get("row"):
        return p["row"]["hjdstart"] - 0.02, p["row"]["hjdstop"] + 0.02
    if p.get("start_mjd") is not None and p.get("end_mjd") is not None:
        return float(p["start_mjd"]) + 2400000.5 - 0.02, float(
            p["end_mjd"]
        ) + 2400000.5 + 0.02
    return None


def priority(p, clocks, training):
    bounds = envelope(p)
    nc = exclusive = 0
    if bounds:
        for k in clocks:
            es, total = centers(k, *bounds, 48)
            nc += total
            exclusive += sum(
                not rivals(k, v, clocks, k["duration_hours"] / 2) for _, v in es
            )
    independent = int(all(vet.telescope(t) != vet.telescope(p) for t in training))
    return (
        int(bounds is None or nc > 0),
        independent,
        int(p.get("association") == "catalog_identifier"),
        int(exclusive > 0),
        min(exclusive, 12),
        -int(p.get("size_bytes") or 0),
    )


def read_curve(p, target, cache):
    if p["mission"] == "SuperWASP":
        row = p["row"]
        url, path, data = ground.resolve(cache, "superwasp", row)
        if url != p["url"]:
            raise ValueError("Manifest URL disagrees with native SuperWASP ID")
        t, y, e, flags = data
        valid = (
            np.isfinite(t)
            & np.isfinite(y)
            & np.isfinite(e)
            & (e > 0)
            & (y > 0)
            & np.isin(flags, [0, 32])
        )
        t, y, e = (x[valid] for x in (t, y, e))
        t = vet.superwasp_bjd(t, row["ra"], row["dec"])
        ident = row["sourceid"].casefold() in {
            str(n).casefold() for n in [target["name"], *target["aliases"]]
        }
        meta = {
            "header_target": row["sourceid"],
            "association": "catalog_identifier" if ident else "aperture_position_only",
        }
    else:
        # history.download uses a public archive allowlist; do not accept file paths in remote case data.
        from history_products import archive_url

        archive_url(p["url"])
        path = history.download(p, cache, 150 * 1024**2, False)
        (t, y, e, flags), meta = archive.read_product(path, p, target)
        valid = np.isfinite(t) & np.isfinite(y)
        if flags is not None:
            valid &= np.asarray(flags) == 0
        t, y = t[valid], y[valid]
        e = None if e is None else np.asarray(e)[valid]
        meta = {**meta, "association": p.get("association", "aperture_position_only")}
    digest = vet.search.file_hash(path)
    if p.get("sha256") and p["sha256"] != digest:
        raise ValueError("Original product digest has changed")
    if len(t) == 0:
        raise ValueError("No usable observations in the original product")
    t, idx = np.unique(t, return_index=True)
    return (t, y[idx], None if e is None else e[idx], None), meta, digest


def test_window(series, clock, epoch, clocks):
    dur = clock["duration_hours"]

    def sliced(t):
        times = series[0]
        sel = slice(*np.searchsorted(times, [t - dur / 6 - 1e-8, t + dur / 6 + 1e-8]))
        small = tuple(None if a is None else a[sel] for a in series)
        region = small[0]
        baseline = np.abs(region - t) >= dur / 24
        exclude = np.zeros(len(region), dtype=bool)
        for alt in clocks:
            events, count = centers(alt, t - dur / 6, t + dur / 6, 64)
            if count > 64:
                # Too many comparison-band events for an isolatable local baseline.
                exclude |= baseline
                break
            for _, at in events:
                exclude |= baseline & (
                    np.abs(region - at) <= alt["duration_hours"] / 48
                )
        clean = (region, small[1], small[2], exclude)
        result = vet_windows.measure(clean, t, dur)
        result["baseline_samples_masked_by_clocks"] = int(exclude.sum())
        return result

    w = sliced(epoch)
    # Avoid the event in its own control baseline. A sparse event has no defined phase.
    # Control phases are chosen solely from the clocks, before reading any flux.
    deltas = (
        [clock["period"] * f for f in (0.25, 1 / 3, 0.4)]
        if clock["period"]
        else [dur / 24 * 5]
    )
    controls = []
    for delta in deltas:
        if delta <= 4.5 * dur / 24:
            continue
        offsets = [epoch - delta, epoch + delta]
        if any(rivals(clock, t, clocks, 4 * dur) for t in offsets):
            continue
        w["control_offset_days"] = delta
        for t in offsets:
            off = sliced(t)
            if vet.adequately_sampled(off):
                controls.append(off["dimming_ppm"])
        break
    w["control_dimmings_ppm"] = controls
    if vet.adequately_sampled(w) and len(controls) == 2:
        w["relative_dimming_ppm"] = w["dimming_ppm"] - float(np.median(controls))
    return w


def evaluate(target, clocks, training, inventory, cache, product_budget, window_budget):
    sep = archive.distance(
        target["ra"], target["dec"], inventory["ra"], inventory["dec"]
    )
    if target["id"] != inventory["target"] or sep is None or sep > 1:
        raise ValueError("Inventory belongs to a different target")
    products = {p["url"]: p for p in inventory["products"]}
    ranked = sorted(
        products.values(), key=lambda p: priority(p, clocks, training), reverse=True
    )
    reports, windows = [], []
    selected = {}
    skips = {
        "discovery_product": 0,
        "no_nominal_epoch_in_metadata": 0,
        "product_budget": 0,
    }
    known = {p["url"] for p in training}
    hashes = set()
    attempts = 0
    for p in ranked:
        if p["url"] in known:
            skips["discovery_product"] += 1
            continue
        b = envelope(p)
        if b and not any(centers(k, *b, 1)[1] for k in clocks):
            skips["no_nominal_epoch_in_metadata"] += 1
            continue
        if attempts >= product_budget:
            skips["product_budget"] += 1
            continue
        attempts += 1
        out = {"url": p["url"], "mission": p["mission"], "metadata_bounds": b}
        reports.append(out)
        try:
            series, meta, digest = read_curve(p, target, cache)
            if (
                p["mission"] != "SuperWASP"
                and p.get("association") == "catalog_identifier"
            ):
                allowed = {
                    vet.host_key(s)
                    for s in [
                        target.get("catalog_id"),
                        *target.get("aliases", []),
                        *inventory.get("catalog_ids", {}),
                    ]
                    if s
                }
                if vet.host_key(meta.get("header_target")) not in allowed:
                    raise ValueError(
                        "FITS header has no documented target cross-identifier"
                    )
            out.update(
                sha256=digest,
                header_target=meta["header_target"],
                association=meta["association"],
                rows=len(series[0]),
                first_bjd_tdb=float(series[0][0]),
                last_bjd_tdb=float(series[0][-1]),
            )
            if digest in hashes or any(digest == x["sha256"] for x in training):
                out["status"] = "duplicate_bytes"
                continue
            hashes.add(digest)
            lists = [
                centers(k, out["first_bjd_tdb"], out["last_bjd_tdb"], window_budget)
                for k in clocks
            ]
            out["predicted"] = sum(n for _, n in lists)
            out["tested"] = 0
            # Round robin ensures competing clocks receive measurements within a product cap.
            for i in range(max((len(events) for events, _ in lists), default=0)):
                for k, (events, _) in zip(clocks, lists):
                    if i >= len(events) or out["tested"] >= window_budget:
                        continue
                    n, t = events[i]
                    dur = k["duration_hours"]
                    eps = uncertainty(k, n)
                    rv = rivals(k, t, clocks, dur / 2 + (eps or 0))
                    origin = vet.independent(
                        {**out, "sha256": digest}, training, t, dur / 48
                    )
                    w = test_window(series, k, t, clocks)
                    w.update(
                        hypothesis=k["id"],
                        cycle=n,
                        epoch_bjd_tdb=t,
                        overlaps_other_clocks=rv,
                        timing_allowance_hours=eps,
                        clock_status="unquantified"
                        if eps is None
                        else "too_uncertain"
                        if eps > dur / 2
                        else "inside_duration",
                        independence=origin,
                        association=meta["association"],
                        sha256=digest,
                        mission=p["mission"],
                    )
                    windows.append(w)
                    out["tested"] += 1
                    if (
                        "relative_dimming_ppm" not in w
                        or meta["association"] != "catalog_identifier"
                        or origin != "independent_observatory"
                    ):
                        continue
                    # Competing reductions of the same telescope/cycle are one observation.
                    # Choose the best sampled aperture without looking at its measured depth.
                    g = (k["id"], n, vet.telescope(out))
                    q = (
                        min(w["comparison_before"], w["comparison_after"], w["inside"]),
                        -float(p.get("cadence_seconds") or 1e8),
                    )
                    if g not in selected or q > selected[g][0]:
                        selected[g] = (q, w)
            out["status"] = (
                "partial_window_budget"
                if out["tested"] < out["predicted"]
                else "windows_checked"
            )
        except (
            ValueError,
            KeyError,
            OSError,
            IndexError,
            TypeError,
            RuntimeError,
        ) as e:
            out.update(status="unavailable", detail=str(e)[:320])
    summary = []
    for k in clocks:
        rows = [w for _, w in selected.values() if w["hypothesis"] == k["id"]]

        def aggregate(rs):
            v = [w["relative_dimming_ppm"] for w in rs]
            return {
                "distinct_observatory_events": len(v),
                "distinct_cycles": len({w["cycle"] for w in rs}),
                "dimmer_than_controls": sum(d > 0 for d in v),
                "median_control_subtracted_depth_ppm": round(float(np.median(v)), 2)
                if v
                else None,
            }

        reliable = [w for w in rows if w["clock_status"] == "inside_duration"]
        summary.append(
            {
                "hypothesis": k["id"],
                "paired_controls_independent": aggregate(rows),
                "nominal_exclusive_predictions": aggregate(
                    [w for w in rows if not w["overlaps_other_clocks"]]
                ),
                "exclusive_with_timing_bounds": aggregate(
                    [
                        w
                        for w in reliable
                        if not w["overlaps_other_clocks"]
                        and all(
                            uncertainty(o, closest(o, w["epoch_bjd_tdb"])[0])
                            is not None
                            for o in clocks
                            if o is not k
                        )
                    ]
                ),
            }
        )
    return {
        "schema": "cross-survey-windows/1",
        "target": target,
        "clocks": clocks,
        "training": training,
        "summary": summary,
        "products": reports,
        "inventory_products": len(products),
        "skipped": skips,
        "window_budget_per_product": window_budget,
        "windows": windows,
        "interpretation": "Frozen predictions, local baselines and two off-event controls. Nominal clocks without timing uncertainties remain exploratory. Same-observatory data and position-only apertures are excluded from independent counts. Overlapping exposures across reductions count once per observatory and predicted event. Noncoverage and weak depth constraints are inconclusive. Crowding, aperture dilution, aliases and correlated noise must be assessed before attribution; no planet confirmation or calibrated rejection significance is assigned.",
    }


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--case", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--cache", type=Path, default=Path("atlas-followup"))
    p.add_argument(
        "--inventory",
        type=Path,
        help="Reuse supplied archive product inventory for this target",
    )
    p.add_argument(
        "--save-inventory",
        type=Path,
        help="Save selection and query provenance for reproduction",
    )
    p.add_argument(
        "--pair-cycles",
        type=int,
        nargs="+",
        default=[],
        help="Explicit possible numbers of elapsed periods between two observed dips; no extrapolation by default",
    )
    p.add_argument("--max-products", type=int, default=8)
    p.add_argument("--max-windows-per-product", type=int, default=256)
    p.add_argument("--radius-arcsec", type=float, default=60)
    p.add_argument("--timeout", type=float, default=20)
    args = p.parse_args()
    if (
        not 1 <= args.max_products <= 100
        or not 1 <= args.max_windows_per_product <= 2000
        or not 0 < args.radius_arcsec <= 180
        or not 0 < args.timeout <= 120
    ):
        p.error("Invalid budget, search radius, or timeout")

    def write(path, obj):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, indent=2, allow_nan=False) + "\n")

    bundle = json.loads(args.case.read_text())
    target, clocks, training = read_case(bundle, args.pair_cycles)
    inventory = (
        json.loads(args.inventory.read_text())
        if args.inventory
        else discover(target, args.radius_arcsec, args.timeout)
    )
    if args.save_inventory:
        write(args.save_inventory, inventory)
    result = evaluate(
        target,
        clocks,
        training,
        inventory,
        args.cache,
        args.max_products,
        args.max_windows_per_product,
    )
    result["host_imaging"] = speckle_imaging.host_followup(
        target, inventory.get("catalog_ids", {}), args.cache
    )
    if "purpose" in bundle:
        result["purpose"] = str(bundle["purpose"])[:1200]
    result["reproduction"] = {
        "command": "python science/cross_survey.py --case CASE.json --inventory INVENTORY.json --cache CACHE --output RESULT.json",
        "max_products": args.max_products,
        "max_windows_per_product": args.max_windows_per_product,
        "pair_cycles": args.pair_cycles,
        "radius_arcsec": args.radius_arcsec,
    }
    result["provenance"] = {
        "case_sha256": vet.search.file_hash(args.case),
        "inventory_sha256": hashlib.sha256(
            json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "survey_queries": inventory.get("sources", []),
        "nearby": inventory.get("nearby", []),
        "catalog_ids": inventory.get("catalog_ids", {}),
        "software_sha256": {
            Path(m.__file__).name: vet.search.file_hash(Path(m.__file__))
            for m in (archive, ground, history, speckle_imaging, vet, vet_windows)
        }
        | {Path(__file__).name: vet.search.file_hash(Path(__file__))},
    }
    write(args.output, result)
    print(
        json.dumps(
            {
                "target": result["target"]["id"],
                "products": len(result["products"]),
                "windows": len(result["windows"]),
                "summary": result["summary"],
            }
        )
    )


if __name__ == "__main__":
    main()
