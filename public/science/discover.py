#!/usr/bin/env python3
"""Claim a blind observing target, search independent observations and record coverage."""

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib import error, parse, request
from uuid import uuid4

import numpy as np
from astropy.io import fits

# Use the same quality mask, time conversion, trend removal and BLS implementation
# as the standalone desk science client. Keep its exact digest in every result.
try:
    import search as transit
except ImportError as exc:
    raise SystemExit(
        "Install requirements.txt and place search.py next to discover.py."
    ) from exc

from history_products import (
    DAY_OFFSETS,
    META,
    MISSION,
    archive_url,
    download,
    product_filename,
    segment_of,
    target_identifier,
)


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def desk(origin, key, action, data):
    url = parse.urlsplit(origin)
    if url.scheme != "https" and not (
        url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1")
    ):
        raise ValueError("Use an HTTPS desk origin, or a local test server.")
    if (
        url.path not in ("", "/")
        or url.username
        or url.password
        or url.fragment
        or url.query
    ):
        raise ValueError("--site must contain only the desk origin.")
    req = request.Request(
        origin.rstrip("/") + "/api/" + action,
        json.dumps(data).encode(),
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    # The desk key must never be forwarded when a service redirects.
    try:
        with request.build_opener(NoRedirect()).open(req, timeout=40) as response:
            return json.load(response)
    except error.HTTPError as exc:
        try:
            detail = json.load(exc).get("error", str(exc))
        except ValueError:
            detail = str(exc)
        raise RuntimeError(f"{action}: {detail}") from exc


def observations(target, override):
    target_name = target_identifier(target)
    prefix, ident = target_name.split()
    mission = MISSION[prefix]
    products = (
        override
        if override is not None
        else target.get("products") or target.get("observations") or []
    )
    by_filename = {}

    def collect(product):
        if isinstance(product, str):
            product = {"url": product}
        raw = product.get("url") or product.get("data_url") or product.get("uri")
        if not raw:
            return
        url = archive_url(raw)
        filename = product_filename(url)
        if not re.fullmatch(
            r"[A-Za-z0-9_.+-]+\.fits(?:\.gz)?", filename, re.IGNORECASE
        ):
            return
        by_filename.setdefault(filename, dict(product, url=url))

    for prod in products:
        collect(prod)
    if override is None:
        if target.get("data_url") and target.get("data_kind") != "product_index":
            collect({"url": target["data_url"], "segment": target.get("sector")})
        # Expand single-product briefs. Use the standard archive TAP record list,
        # then validate identity and remove duplicate reductions by FITS headers.
        if not target.get("segment_count"):
            target_string = (
                ident
                if mission == "TESS"
                else ("kplr" if mission == "Kepler" else "ktwo") + ident.zfill(9)
            )
            suffix = "lc.fits" if mission == "TESS" else "llc.fits"
            q = f"SELECT TOP 1000 access_url FROM ivoa.obscore WHERE obs_collection='{mission}' AND target_name='{target_string}' AND access_url LIKE '%{suffix}'"
            u = "https://mast.stsci.edu/vo-tap/api/v0.1/caom/sync?" + parse.urlencode(
                {"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": q}
            )
            with request.urlopen(u, timeout=45) as f:
                rows = csv.DictReader(io.StringIO(f.read(2_000_000).decode()))
            if "access_url" not in (rows.fieldnames or []):
                raise ValueError(
                    "MAST product lookup did not return the expected table."
                )
            for row in rows:
                fn = product_filename(row["access_url"])
                if "_lc.fits" in fn or "_llc.fits" in fn:
                    collect({"url": row["access_url"]})

    def preference(pair):
        filename, _ = pair
        # Published long-cadence Kepler products are less expensive; SPOC 2-min
        # TESS avoids selecting overlapping fast and ordinary reductions.
        priority = 0 if filename.endswith(("_llc.fits", "-s_lc.fits")) else 1
        return (priority, filename)

    grouped = {}
    for fn, pd in sorted(by_filename.items(), key=preference):
        seg = segment_of(pd)
        key = ("s", seg) if seg is not None else ("file", fn)
        grouped.setdefault(key, pd)
    choices = sorted(
        grouped.values(),
        key=lambda p: (
            segment_of(p) if segment_of(p) is not None else -1,
            product_filename(p["url"]),
        ),
    )
    return choices


def tranche(choices, excluded, count):
    # Relative to the recorded inventory: use adjacent segments by default so a
    # held-out epoch is meaningful and long gaps do not dominate grid resolution.
    if not excluded:
        return choices[:count]
    fresh = [p for p in choices if product_filename(p["url"]) not in excluded]
    if not fresh:
        return []
    if len(fresh) >= min(3, count):
        return fresh[:count]
    anchors = [p for p in choices if p not in fresh]
    # Retain the newest previous measurements as a training baseline when only
    # one or two new segments are available. Never fit on withheld observations.
    return (
        anchors[-max(0, count - len(fresh)) :] if len(fresh) < count else []
    ) + fresh[:count]


def ephemerides(dossier):
    target = dossier["target"]
    raw = target.get("known_ephemerides", dossier.get("known_ephemerides"))
    if raw is None:
        raw = []
        catalog_available = False
    else:
        catalog_available = True
    result = []

    def number(value):
        try:
            v = float(value)
            return v if math.isfinite(v) else None
        except (TypeError, ValueError):
            return None

    for x in raw:
        epoch = number(x.get("epoch_bjd_tdb"))
        if epoch is None:
            e = number(x.get("epoch"))
            base = (
                str(x.get("time_format", x.get("time_system", "")))
                .strip()
                .lower()
                .replace(" ", "_")
            )
            if e is not None and base in DAY_OFFSETS:
                epoch = e + DAY_OFFSETS[base]
        if epoch is not None and not 2_000_000 < epoch < 3_000_000:
            epoch = None
        p = number(x.get("period_days"))
        d = number(x.get("duration_hours"))
        info = {
            "name": str(x.get("name") or "Unnamed catalog signal"),
            "source": str(x.get("source") or ""),
            "match": x.get("match"),
            "disposition": x.get("disposition"),
            "period_days": p,
            "epoch_bjd_tdb": epoch,
            "duration_hours": d,
        }
        info["maskable"] = (
            p is not None
            and p > 0
            and epoch is not None
            and d is not None
            and 0 < d / 24 < p / 3
        )
        result.append(info)
    return result, catalog_available


def read_products(target, inventory, known, args):
    segments = []
    skipped = []
    used = set()
    name = target_identifier(target)
    remaining = args.max_mib * (2**20)
    for pd in inventory:
        try:
            path = download(pd, args.cache, remaining, args.products is not None)
            remaining -= path.stat().st_size
            with fits.open(path, memmap=False) as hdus:
                table = next(
                    (
                        h
                        for h in hdus
                        if isinstance(h, fits.BinTableHDU) and "TIME" in h.columns.names
                    ),
                    None,
                )
                if table is None:
                    raise ValueError("Missing time-series HDU.")
                flux = next(
                    (
                        c
                        for c in ("PDCSAP_FLUX", "KSPSAP_FLUX", "SAP_FLUX")
                        if c in table.columns.names
                    ),
                    None,
                )
                if not flux:
                    raise ValueError("Unsupported linear light-curve flux column.")
            series, header = transit.fits_series(path, flux)
            if header.get("header_target") != name:
                raise ValueError("FITS target identity missing or differs from claim.")
            t, y, dy, reduction = transit.prepare(series, args.trend_days)
        except (OSError, ValueError, RuntimeError, KeyError) as exc:
            skipped.append({"url": pd["url"], "reason": str(exc)[:400]})
            continue
        seg = header.get(META[MISSION[name.split()[0]]])
        key = (header["header_target"], seg)
        if seg is None or key in used:
            skipped.append(
                {
                    "url": pd["url"],
                    "reason": "unknown or repeated physical observing segment",
                }
            )
            continue
        used.add(key)
        mask = np.zeros(len(t), dtype=bool)
        for k in known:
            if k["maskable"]:
                dt = (t - k["epoch_bjd_tdb"] + k["period_days"] / 2) % k[
                    "period_days"
                ] - k["period_days"] / 2
                mask |= np.abs(dt) <= 0.75 * k["duration_hours"] / 24
        src = {
            "segment": int(seg),
            "header_target": name,
            "filename": product_filename(pd["url"]),
            "data_url": pd["url"],
            "sha256": transit.file_hash(path),
            "url": pd["url"],
            "flux_column": flux,
            "start_bjd_tdb": float(t[0]),
            "end_bjd_tdb": float(t[-1]),
            "rows_read": reduction["rows_read"],
            "rows_quality_selected": len(t),
            "rows_known_masked": int(mask.sum()),
            "rows_used": int((~mask).sum()),
        }
        segments.append({"t": t, "y": y, "dy": dy, "ok": ~mask, "source": src})
    segments.sort(key=lambda s: s["t"][0])
    clean = []
    for s in segments:
        if clean and clean[-1]["t"][-1] >= s["t"][0]:
            skipped.append(
                {
                    "url": s["source"]["data_url"],
                    "reason": "overlapping physical observation window",
                }
            )
            continue
        clean.append(s)
    return clean, skipped


def weighted(y, dy, mask):
    w = 1 / dy[mask] ** 2
    return np.average(y[mask], weights=w), 1 / np.sqrt(w.sum())


def holdout(s, period, epoch, duration_hours, apply_mask=True):
    ok = s["ok"] if apply_mask else np.ones(len(s["t"]), dtype=bool)
    t, y, dy = (s[k][ok] for k in ("t", "y", "dy"))
    duration = duration_hours / 24
    if len(t) < 30:
        return {"events": 0, "tested": False}

    # Compare to local baselines for each covered event, averaging events by
    # inverse variance. Never refit a period, epoch, depth or duration in holdout.
    def measure(offset):
        trial_epoch = epoch + period * offset
        n = np.rint((t - trial_epoch) / period).astype(int)
        dt = np.abs(t - trial_epoch - n * period)
        ins = dt <= duration / 2
        base = (dt >= duration) & (dt <= min(3 * duration, 0.49 * period))
        means = []
        errs = []
        times = []
        for cycle in np.unique(n[ins]):
            a = (n == cycle) & ins
            b = (n == cycle) & base
            if a.sum() < 3 or b.sum() < 6:
                continue
            fin, ei = weighted(y, dy, a)
            fout, eo = weighted(y, dy, b)
            means.append((fout - fin) * 1e6)
            errs.append(np.hypot(ei, eo) * 1e6)
            times.append(float(trial_epoch + cycle * period))
        if not means:
            return None
        w = 1 / np.asarray(errs) ** 2
        return (
            float(np.average(means, weights=w)),
            float(1 / math.sqrt(w.sum())),
            times,
            means,
        )

    m = measure(0)
    if m is None:
        return {"events": 0, "tested": False}
    depth, formal, times, per_event = m
    # Alternative phases estimate local background variability. They are not
    # independent null trials or a false-alarm probability.
    controls = []
    for p in np.arange(1, 32) / 32:
        if min(p, 1 - p) * period < 2 * duration:
            continue
        shifted = measure(p)
        if shifted and len(shifted[2]) >= max(1, len(times) - 1):
            controls.append(shifted[0])
    scatter = (
        float(np.median(np.abs(controls - np.median(controls))) * 1.4826)
        if len(controls) >= 8
        else None
    )
    error_floor = max(formal, scatter or 0.0)
    return {
        "tested": True,
        "events": len(times),
        "depth_ppm": depth,
        "formal_error_ppm": formal,
        "control_phase_mad_ppm": scatter,
        "depth_over_noise": depth / error_floor,
        "control_phase_count": len(controls),
        "control_phases_deeper": sum(bool(v >= depth) for v in controls),
        "dimming_events": sum(bool(v > 0) for v in per_event),
        "first_event_bjd_tdb": times[0],
        "last_event_bjd_tdb": times[-1],
    }


def aggregate(parts):
    return tuple(
        np.concatenate([s[key][s["ok"]] for s in parts]) for key in ("t", "y", "dy")
    )


def fit(parts, args):
    t, y, dy = aggregate(parts)
    opts = SimpleNamespace(
        min_period=args.min_period,
        max_period=args.max_period,
        durations_hours=args.durations_hours,
        grid_samples=args.grid_samples,
        max_trials=args.max_trials,
    )
    period_min, max_trial = args.min_period, args.max_trials
    span = t[-1] - t[0]
    shortest = min(args.durations_hours) / 24
    trials = 1 + math.ceil(
        math.log(min(args.max_period, span / 2) / period_min)
        / math.log1p(shortest / (span * args.grid_samples))
    )
    if trials <= max_trial:
        report = transit.search(t, y, dy, opts)
        return report, {
            "strategy": "joint logarithmic period grid across training segments",
            "global_grid_complete": True,
            "windows": [report["grid"]],
        }
    # Sparse, multi-year baselines have too many resolvable periods for the
    # bounded global grid. Search each segment then refine near its strongest
    # peak on the joint training data; record exactly what was tested.
    single = []
    for s in parts:
        st, sy, sd = aggregate([s])
        base = st[-1] - st[0]
        if base <= 2 * period_min:
            continue
        single.append(transit.search(st, sy, sd, opts))
    if not single:
        raise ValueError("Training segments have insufficient individual baselines.")
    windows = []
    for r in single:
        # One individual-sector Fourier resolution element at this period,
        # limited to 2% to keep long-baseline search tractable.
        p = r["period_days"]
        half = p * min(0.02, 0.5 * p / r["grid"]["baseline_days"])
        low = max(period_min, p - half)
        high = min(args.max_period, p + half)
        if high > low:
            windows.append((low, high))
    merged = []
    for lo, hi in sorted(windows):
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    estimates = [
        1
        + math.ceil(
            math.log(hi / lo) / math.log1p(shortest / (span * args.grid_samples))
        )
        for lo, hi in merged
    ]
    if sum(estimates) > max_trial:
        raise ValueError(
            "The separated-season refinement exceeds --max-trials. Increase budget or choose a narrower range."
        )
    best = None
    grids = []
    for lo, hi in merged:
        local = SimpleNamespace(**{**vars(opts), "min_period": lo, "max_period": hi})
        r = transit.search(t, y, dy, local)
        grids.append(r["grid"])
        if best is None or r["model_snr"] > best["model_snr"]:
            best = r
    if best is None:
        raise ValueError("No joint search window was available.")
    return best, {
        "strategy": "complete per-segment grids followed by joint restricted period refinements",
        "global_grid_complete": False,
        "per_segment": [r["grid"] for r in single],
        "windows": grids,
    }


def match_peak(report, known):
    matches = []
    p = report["period_days"]
    epoch = report["epoch_bjd_tdb"]
    for k in known:
        kp = k["period_days"]
        if not kp or kp <= 0:
            continue
        for harmonic in (1.0, 0.5, 2.0, 1 / 3, 3.0):
            delta = abs(p / (harmonic * kp) - 1)
            if delta > 0.005:
                continue
            off = None
            if k["epoch_bjd_tdb"] is not None:
                clock = min(kp, p)
                off = (
                    abs((epoch - k["epoch_bjd_tdb"] + clock / 2) % clock - clock / 2)
                    * 24
                )
            compatible = off is not None and off <= max(
                report["duration_hours"], k.get("duration_hours") or 0
            )
            matches.append(
                {
                    "name": k["name"],
                    "source": k["source"],
                    "period_ratio": harmonic,
                    "fractional_period_difference": delta,
                    "epoch_offset_hours": off,
                    "consistent_clock": compatible,
                    "classification": "catalog_clock_match"
                    if compatible and harmonic == 1
                    else "possible_catalog_alias",
                }
            )
    return matches


def depth_diagnostic(cluster, first, second):
    a, b = cluster[first], cluster[second]
    if None in [*a, *b]:
        return None
    return abs(a[0] - b[0]) / max(1.0e-12, math.hypot(a[1], b[1]))


def analyse(dossier, inventory, args):
    target = dossier["target"]
    name = target_identifier(target)
    known, available = ephemerides(dossier)
    parts, skipped = read_products(target, inventory, known, args)
    report = {
        "schema": "transit-discovery/1",
        "evidence_type": "transit",
        "target": name,
        "target_id": target["id"],
        "method": "Weighted Astropy BoxLeastSquares on masked training segments; later unfit segment tested at frozen clock and duration using local baseline differences and phase-shift controls.",
        "products": [s["source"] for s in parts],
        "skipped_products": skipped,
        "period_limits_days": [args.min_period, args.max_period],
        "min_period_days": args.min_period,
        "max_period_days": args.max_period,
        "known_ephemerides": known,
        "catalog_check_available": available,
        "catalog_status": target.get("catalog_status"),
        "flags": [],
        "software": {
            "client_sha256": transit.file_hash(Path(__file__)),
            "search_sha256": transit.file_hash(Path(transit.__file__)),
            "numpy": np.__version__,
            "astropy": transit.importlib.metadata.version("astropy"),
        },
        "settings": {
            "durations_hours": args.durations_hours,
            "trend_days": args.trend_days,
            "grid_samples": args.grid_samples,
            "max_trials": args.max_trials,
            "known_full_window_durations": 1.5,
            "max_products": args.max_products,
            "max_mib": args.max_mib,
            "train_snr_min": 8,
            "holdout_snr_min": 4,
            "holdout_min_events": 2,
        },
        "checks_outstanding": [
            "pixel and centroid localization",
            "neighbour contamination and eclipsing binaries",
            "external ephemeris, literature and publication search",
            "calibrated astrophysical false-positive and noise probabilities",
        ],
    }

    def done(code, detail, reason):
        report.update(outcome=code, classification=detail, summary=f"{name}: {reason}")
        return report

    parts = [
        s
        for s in parts
        if s["source"]["rows_used"] >= 30
        and np.ptp(s["t"][s["ok"]]) > 2 * args.min_period
    ]
    if not parts:
        return done(
            "insufficient",
            "insufficient_data",
            "No disjoint usable observing segment remained after quality and known-event masks.",
        )
    # Last available segment is untouched during all grid searches and tuning.
    training = parts[:-1] if len(parts) >= 2 else parts
    withheld = parts[-1] if len(parts) >= 2 else None
    report["training_segments"] = [s["source"]["segment"] for s in training]
    report["holdout_segment"] = withheld["source"]["segment"] if withheld else None
    for s in parts:
        s["source"]["role"] = "holdout" if s is withheld else "training"
    recovered = []
    for k in known:
        if not k["maskable"]:
            continue
        measures = [
            holdout(s, k["period_days"], k["epoch_bjd_tdb"], k["duration_hours"], False)
            for s in parts[:4]
        ]
        if any(
            m.get("tested") and m["events"] >= 2 and m["depth_over_noise"] >= 4
            for m in measures
        ):
            recovered.append(k["name"])
    report["known_clocks_seen_before_mask"] = list(dict.fromkeys(recovered))
    try:
        peak, grid = fit(training, args)
    except ValueError as exc:
        return done("insufficient", "grid_or_data_limit", str(exc))
    report["training_peak"] = peak
    report["search_plan"] = grid
    for field in ("period_days", "epoch_bjd_tdb", "duration_hours", "depth_ppm"):
        report[field] = peak[field]
    report["data_url"] = training[0]["source"]["data_url"]
    report["sha256"] = training[0]["source"]["sha256"]
    matched = match_peak(peak, known)
    report["catalog_period_matches"] = matched
    if withheld:
        validation = holdout(
            withheld, peak["period_days"], peak["epoch_bjd_tdb"], peak["duration_hours"]
        )
        report["holdout"] = validation
    else:
        validation = None
    if matched:
        if any(m["classification"] == "catalog_clock_match" for m in matched):
            return done(
                "known_signal",
                "catalog_clock_match",
                "The residual training peak matches a catalog period and phase. Recorded as catalog-associated.",
            )
        return done(
            "vetoed",
            "possible_catalog_alias",
            "The strongest residual peak lies near a catalog period or orbital harmonic. Resolve the possible association in follow-up.",
        )
    if (
        not peak.get("model_snr")
        or peak["model_snr"] < 8
        or peak["diagnostics"]["events_with_at_least_3_cadences"] < 3
    ):
        if recovered:
            return done(
                "known_signal",
                "known_clock_only",
                "A catalog signal is measurable before masking. The residual peak failed the training triage thresholds.",
            )
        return done(
            "no_signal",
            "no_threshold_passing_peak",
            "The strongest searched residual failed the training S/N or three-observed-event screen. Sensitivity is uncalibrated.",
        )
    if (
        validation is None
        or not validation["tested"]
        or validation["events"] < 2
        or validation["control_phase_count"] < 8
    ):
        return done(
            "insufficient",
            "needs_independent_epochs",
            f"Training peak at {peak['period_days']:.6f} d. Too few disjoint holdout events or controls for an independent timing test.",
        )
    if (
        validation["depth_over_noise"] < 4
        or validation["dimming_events"] < 2
        or validation["control_phases_deeper"] > 1
    ):
        return done(
            "unreproduced",
            "locked_holdout_failed",
            f"Training peak at {peak['period_days']:.6f} d and {peak['depth_ppm']:.0f} ppm. The fixed clock gave {validation['depth_ppm']:.0f} ppm across {validation['events']} held-out events and failed the independent screen.",
        )
    depth = peak["diagnostics"]["depth_and_formal_error"]
    odd = depth_diagnostic(depth, "depth_odd_ppm", "depth_even_ppm")
    secondary = depth["depth_phased_ppm"]
    diag = []
    if odd and odd > 4:
        diag.append("odd/even depths differ by >4 formal standard errors")
    if (
        None not in secondary
        and secondary[1] > 0
        and secondary[0] > max(4 * secondary[1], 0.15 * peak["depth_ppm"])
    ):
        diag.append("significant half-phase secondary dimming")
    if not 0.3 <= validation["depth_ppm"] / peak["depth_ppm"] <= 3:
        diag.append("held-out depth is inconsistent with training depth")
    if (
        peak["diagnostics"]["harmonic_delta_log_likelihood"] is not None
        and peak["diagnostics"]["harmonic_delta_log_likelihood"] > 0
    ):
        diag.append(
            "sinusoidal variation fits training data better than the transit box"
        )
    report["flags"] = diag
    if diag:
        return done(
            "vetoed",
            "needs_false_positive_followup",
            "The timing recurred, with outstanding vetoes: " + ", ".join(diag) + ".",
        )
    if not available or any(not k["maskable"] for k in known):
        return done(
            "insufficient",
            "needs_catalog_followup",
            "The timing recurred, but the catalog inventory or a known ephemeris was incomplete. Resolve source associations.",
        )
    return done(
        "candidate",
        "unreviewed_candidate_needs_followup",
        f"Unmatched {peak['period_days']:.6f}-day peak survived the local catalog and holdout screens across {validation['events']} held-out events. Independent scientific vetting is required.",
    )


def saved(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    os.replace(tmp, path)


def profile(dossier, args):
    settings = {
        name: getattr(args, name)
        for name in (
            "max_products",
            "min_period",
            "max_period",
            "durations_hours",
            "grid_samples",
            "trend_days",
            "max_trials",
        )
    }
    ep, available = ephemerides(dossier)
    clocks = sorted(json.dumps(k, sort_keys=True, separators=(",", ":")) for k in ep)
    recipe = [
        settings,
        available,
        clocks,
        np.__version__,
        transit.importlib.metadata.version("astropy"),
        transit.file_hash(Path(__file__)),
        transit.file_hash(Path(transit.__file__)),
    ]
    return hashlib.sha256(
        json.dumps(recipe, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def submit_payload(report):
    packet = dict(report)
    packet.pop("coverage_receipts", None)
    refs = packet.get("known_ephemerides", [])
    packet["known_ephemeris_count"] = len(refs)
    packet["known_ephemerides"] = refs[:32]
    packet["known_clocks_seen_before_mask"] = packet.get(
        "known_clocks_seen_before_mask", []
    )[:32]
    if len(json.dumps(packet, separators=(",", ":")).encode()) > 59500:
        raise ValueError(
            "Submission exceeds the desk report limit. Complete evidence is saved locally."
        )
    return packet


def coverage_payload(report):
    # Keep the operational register small; the full search is always retained locally.
    fields = (
        "schema",
        "outcome",
        "classification",
        "coverage_scope",
        "profile_id",
        "remaining_products",
        "eligible_products",
        "complete_for_profile",
        "inventory_complete",
        "coverage_receipts",
        "release",
        "method",
        "summary",
        "target",
        "target_id",
        "products",
        "min_period_days",
        "max_period_days",
        "period_limits_days",
        "training_segments",
        "skipped_products",
        "holdout_segment",
        "holdout",
        "search_plan",
        "catalog_status",
        "known_clocks_seen_before_mask",
        "settings",
        "flags",
        "software",
    )
    packet = {k: report[k] for k in fields if k in report}
    # The per-product rows retain digests and role even for unusually long host histories.
    if len(json.dumps(packet, separators=(",", ":")).encode()) > 82500:
        packet.pop("coverage_receipts", None)
    if len(json.dumps(packet, separators=(",", ":")).encode()) > 84500:
        raise ValueError(
            "Coverage packet exceeds the desk limit. Complete evidence is saved locally."
        )
    return packet


def quick_run(dossier, override, args):
    target = dossier["target"]
    profile_id = profile(dossier, args)
    history = {}
    for entry in dossier.get("coverage", []):
        previous = entry.get("report", {})
        if (
            previous.get("profile_id") != profile_id
            or previous.get("outcome") == "insufficient"
            or target.get("release") != previous.get("release")
        ):
            continue
        # Every retained credit carries the actual SHA and analysis role.
        credits = list(previous.get("coverage_receipts", []))
        for product in previous.get("products", []):
            credits.append(
                [
                    product.get("filename"),
                    product.get("sha256"),
                    product.get("coverage_role"),
                ]
            )
        for credit in credits:
            if (
                isinstance(credit, list)
                and len(credit) == 3
                and isinstance(credit[0], str)
                and re.fullmatch("[0-9a-f]{64}", str(credit[1]))
                and credit[2] in ("searched", "fixed_clock_test")
            ):
                history[credit[0]] = credit
    retrieval_error = None
    try:
        all_products = observations(target, override)
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        all_products = []
        retrieval_error = str(exc)
    product_names = {product_filename(p["url"]) for p in all_products}
    prior_products = set(history) & product_names
    selection = tranche(all_products, prior_products, args.max_products)
    report = analyse(dossier, selection, args)
    covered = set(prior_products)
    for product in report["products"]:
        if not report.get("search_plan"):
            continue
        if product.get("role") == "training":
            product["coverage_role"] = "searched"
        elif product.get("role") == "holdout" and report.get("holdout", {}).get(
            "tested"
        ):
            product["coverage_role"] = "fixed_clock_test"
        if product.get("coverage_role") and report["outcome"] != "insufficient":
            covered.add(product["filename"])
            history[product["filename"]] = [
                product["filename"],
                product["sha256"],
                product["coverage_role"],
            ]
    expected = target.get("segment_count")
    complete_inventory = (
        isinstance(expected, int) and expected > 0 and len(all_products) == expected
    )
    report.update(
        profile_id=profile_id,
        remaining_products=max(
            len(product_names), expected if isinstance(expected, int) else 0
        )
        - len(covered),
        eligible_products=len(product_names),
        coverage_receipts=[history[name] for name in sorted(covered)],
        complete_for_profile=bool(
            product_names
            and complete_inventory
            and covered == product_names
            and report["outcome"] != "insufficient"
        ),
        coverage_scope="Profile covers one preferred standard light curve per listed mission segment, as either a searched training file or a fixed-clock validation file. Alternate cadences and other pipelines are outside this profile.",
        inventory_complete=complete_inventory,
        release=target.get("release"),
    )
    if prior_products and not selection and not retrieval_error:
        report["summary"] = (
            report["target"]
            + ": No fresh archive segments remain for the supplied search profile."
        )
    if retrieval_error:
        report["flags"].append(
            "Archive inventory retrieval failed: " + retrieval_error[:350]
        )
        report["summary"] = (
            report["target"]
            + ": Could not retrieve a usable observation inventory. Retry this target."
        )
    return report


def full_run(dossier, override, args):
    import baseline
    from history_products import gather, prepare_history

    target = dossier["target"]
    known, catalog_available = ephemerides(dossier)
    import world_observations as world

    try:
        name = target_identifier(target)
    except ValueError:
        name = target.get("catalog_id") or target.get("name") or target["id"]
        products, inventory = (
            [],
            {
                "mode": "live_and_indexed",
                "queried_utc": world.now(),
                "status": [],
                "sources": [],
                "invalid": [],
                "live_queries_complete": False,
            },
        )
    else:
        products, inventory = gather(target, override, args.indexed_only)
    world_enabled = override is None and not args.indexed_only
    selected = products[: args.max_products]
    parts, receipts, skipped, exposure_days = prepare_history(
        target, selected, known, args
    )
    native_receipts = list(receipts)
    archive_receipts = []
    rv_results = []
    ledger_rows = []
    query_reports = []
    contributing = []
    world_summary = {}
    if world_enabled:
        nominations = list(getattr(args, "observation_url", ()) or ())
        if (
            target.get("data_url")
            and (str(target.get("id", "")).startswith("ext-") or not products)
            and target.get("data_kind") != "product_index"
        ):
            nominations.append(target["data_url"])
        world_summary, query_reports, found = world.collect(
            target,
            args.cache,
            nominations,
            getattr(args, "max_services", None),
            all_cone_catalogues=getattr(args, "all_cone_catalogues", False),
        )
        native_urls = {r["url"] for r in native_receipts}
        remote = [pair for pair in found if pair[0]["url"] not in native_urls]
        remote_count = len(remote)
        budget = (
            None
            if args.max_mib is None
            else max(
                0,
                args.max_mib * 2**20
                - sum(p.get("bytes", 0) for p in [*native_receipts, *skipped]),
            )
        )
        file_limit = (
            None
            if args.max_products is None
            else max(0, args.max_products - len(selected))
        )
        extracted = world.inspect(remote, target, args.cache, budget, file_limit)
        ledger_rows = [r for r, _ in found] + [r for r, _ in remote[remote_count:]]
        archive_receipts, contributing, rv_results = world.incorporate(
            parts, extracted, known
        )
        from feros_followup import reduce_discovered

        feros_result = reduce_discovered(
            found,
            target,
            args.cache,
            limited=file_limit is not None or budget is not None,
        )
        if feros_result:
            rv_results.append(feros_result)
        import specialist_archives

        screened_specialist = set()
        for r, o in found:
            if o.get("source") not in (
                "DACE spectroscopy",
                "CARMENES DR1",
            ) or not hasattr(specialist_archives, "screen_available_velocities"):
                continue
            if file_limit is not None or budget is not None:
                r["note"] += (
                    " Alternate velocity pipeline pending unrestricted specialist pass."
                )
                continue
            key = (o.get("source"), o.get("access_url"))
            if key in screened_specialist:
                continue
            screened_specialist.add(key)
            try:
                screens = specialist_archives.screen_available_velocities(
                    o,
                    target,
                    args.cache / "specialist_archives",
                    [v["period_days"] for v in known if v.get("period_days")],
                )
            except (ValueError, RuntimeError, TypeError, OSError) as exc:
                r.update(status="needs_reduction", note=str(exc)[:1800])
                continue
            for result in screens:
                rv_results.append(result)
                if (
                    result.get("status") == "screened"
                    and result.get("identity_verified")
                    and result.get("source_sha256")
                ):
                    evidence_url = world.link(result.get("data_url"))
                    entry = dict(
                        r,
                        url=evidence_url or r["url"],
                        sha256=result["source_sha256"],
                        classification="radial_velocity",
                        status="analyzed",
                        origin_id=(
                            "velocity:"
                            + str(result.get("instrument"))
                            + ":"
                            + result["source_sha256"]
                        )[:512],
                        method="Instrument-specific residual-velocity search with time-disjoint validation.",
                        identity={
                            "basis": "identifier",
                            "value": str(
                                result.get("identity_description")
                                or "Publisher identity verified"
                            )[:1200],
                        },
                        note=f"{result.get('rows_used')} distinct quality-selected velocity measurements; held-out result recorded in the research report.",
                    )
                    ledger_rows.append(entry)
        parts.sort(key=lambda p: p["t"][0])
    filename_to_hash = {r["filename"]: r["sha256"] for r in receipts}
    unique = {}
    for r in [*receipts, *archive_receipts]:
        if r["sha256"] in unique:
            unique[r["sha256"]].setdefault("identical_products", []).append(r["url"])
        else:
            unique[r["sha256"]] = r
    remaining = len(products) - len(receipts)
    cadences = sum(int(part["ok"].sum()) for part in parts)
    bounds = [(float(p["t"][p["ok"]][0]), float(p["t"][p["ok"]][-1])) for p in parts]
    first = min((a for a, b in bounds), default=None)
    last = max((b for a, b in bounds), default=None)
    span = last - first if first is not None else 0.0
    high = min(span, args.max_period) if args.max_period is not None else span
    settings = {
        "history_min_period": args.min_period,
        "history_max_period": high,
        "history_durations_hours": args.durations_hours,
        "history_max_trials": args.max_trials,
        "history_max_raw": max(8000000, sum(len(part["t"]) for part in parts)),
    }
    software = {
        name: transit.file_hash(Path(__file__).with_name(name))
        for name in (
            "discover.py",
            "search.py",
            "history_products.py",
            "corot_archive.py",
            "baseline.py",
            "archive_inventory.py",
            "ground_archive.py",
            "world_observations.py",
            "catalog_observations.py",
            "vo_registry.py",
            "vo_dal.py",
            "vo_conesearch.py",
            "publications_inventory.py",
            "specialist_archives.py",
            "spectrum_velocities.py",
            "feros_followup.py",
            "koa_hires.py",
            "vo_timeseries.py",
        )
        if Path(__file__).with_name(name).is_file()
    }
    recipe = {
        "software": software,
        "period_ceiling": args.max_period,
        "minimum": args.min_period,
        "durations": args.durations_hours,
        "max_trials": args.max_trials,
        "trend_days": args.trend_days,
        "mode": inventory["mode"],
        "max_products": args.max_products,
        "max_mib": args.max_mib,
        "all_cone_catalogues": getattr(args, "all_cone_catalogues", False),
        "known": known,
        "numpy": np.__version__,
        "astropy": transit.importlib.metadata.version("astropy"),
    }
    fingerprint = hashlib.sha256(
        json.dumps(recipe, sort_keys=True).encode()
    ).hexdigest()
    joint = None
    failure = None
    if cadences and high > args.min_period:
        try:
            joint = baseline.search_history(parts, known, settings)
        except (ValueError, RuntimeError) as exc:
            failure = str(exc)
    else:
        failure = "Insufficient usable observations for the period interval."
    native_rows, native_queries = world.ledger_native(
        target,
        native_receipts,
        skipped,
        inventory["sources"],
        bool(joint and joint.get("triage_status") != "insufficient_data"),
    )
    if joint and joint.get("triage_status") != "insufficient_data":
        for r in contributing:
            r.update(
                status="analyzed",
                method="Joint multi-season transit search with independently identified flux measurements.",
            )
    ledger_rows = world.deduplicate([*ledger_rows, *native_rows])
    query_reports += native_queries
    flags = []
    if failure:
        flags.append(failure)
    if remaining:
        flags.append(
            f"{remaining} inventory products were unavailable or outside the requested budget."
        )
    if (
        inventory["mode"] == "live_and_indexed"
        and not inventory["live_queries_complete"]
    ):
        flags.append(
            "At least one live archive lookup was incomplete. See per-source inventory."
        )
    if inventory["invalid"]:
        flags.append("Some archive records could not be interpreted.")
    pinned = target.get("products") or []
    indexed_names = {
        product_filename(p.get("url") or archive_url(p["uri"]))
        for p in pinned
        if isinstance(p, dict) and (p.get("url") or p.get("uri"))
    }
    count_dates = set()
    for part in parts:
        count_dates.update(
            np.unique(np.floor(part["t"][part["ok"]] + 0.5)).astype(int).tolist()
        )
    full = {
        "baseline_days": span,
        "cadences": cadences,
        "observed_bjd_calendar_days": len(count_dates),
        "native_quality_selected_exposure_days": exposure_days,
        "first_bjd_tdb": first,
        "last_bjd_tdb": last,
        "pinned_products_read": len(indexed_names.intersection(filename_to_hash)),
        "pinned_products_listed": len(indexed_names),
        "contributing_products": len(parts),
        "missions": sorted({p["source"]["mission"] for p in parts}),
        "requested_period_limits_days": [args.min_period, high],
        "restricted_search": True,
        "all_indexed_files_read": bool(
            indexed_names and indexed_names.issubset(filename_to_hash)
        ),
    }
    if world_enabled and any(
        q["status"] not in {"complete", "not_queried"} for q in query_reports
    ):
        flags.append("Some worldwide archive queries remain incomplete.")
    state = classify_history(joint, known, catalog_available)
    if failure:
        state.update(
            outcome="insufficient",
            classification="incomplete_computation",
            detail=failure,
        )
    summary = (
        f"{name}: {len(receipts)} of {len(products)} inventoried light-curve products read; "
        f"{cadences:,} quality-selected, de-duplicated samples spanning {span:,.1f} days. {state.pop('detail')}"
        + (
            f" Worldwide queries recorded {len(ledger_rows)} archive products or references."
            if world_enabled
            else ""
        )
    )
    # Completion means the declared live sources and this bounded algorithm were processed.
    # Old tranche coverage and independently fitted seasons never supply completion credit.
    inventory_ok = (
        inventory["live_queries_complete"]
        and (
            not world_enabled
            or (
                all(q["status"] == "complete" for q in query_reports)
                and all(r["status"] in {"analyzed", "found"} for r in ledger_rows)
            )
        )
        and not inventory["invalid"]
        and not remaining
    )
    report = {
        "schema": "transit-discovery/2",
        "search_family": "full_history_v2",
        "run_id": uuid4().hex,
        "profile_id": fingerprint,
        "evidence_type": "transit",
        "release": target.get("release"),
        "target_id": target["id"],
        "target": name,
        "method": "Joint full-baseline transit screening with short-period folding and event-pair hypotheses, followed by a time-disjoint validation when available.",
        "coverage_scope": "Usable exposures in the named inventories; alternative reductions contribute only independent samples. Period hypotheses and budgets are recorded.",
        "full_history": full,
        "inventory": inventory,
        "worldwide_inventory": {
            "enabled": world_enabled,
            "providers": world_summary,
            "query_reports": query_reports,
            "observations": ledger_rows,
            "scope": "Public products returned by the stated archive, dataset and web queries. Registered facilities, deposited literature data and nominated files have different coverage.",
            "photometry_series_contributing": len(contributing),
            "raw_sources_with_rv_analysis": len(
                {
                    r.get("data_url") or r.get("url")
                    for r in rv_results
                    if r.get("status") == "screened" or "result" in r
                }
            ),
            "radial_velocity_results": rv_results,
        },
        "inventory_complete": bool(inventory_ok),
        "remaining_products": remaining,
        "eligible_products": len(unique) + remaining,
        "processed_files": len(receipts),
        "products": list(unique.values()),
        "skipped_products": skipped,
        "inventory_products": len(products),
        "settings": recipe,
        "software": software,
        "flags": flags,
        "search_result": joint,
        "summary": summary,
        "catalog_check_available": catalog_available,
        "complete_for_profile": bool(
            inventory_ok and joint and state["outcome"] != "insufficient"
        ),
        **state,
    }
    if parts:
        report.update(
            data_url=parts[0]["source"]["url"], sha256=parts[0]["source"]["sha256"]
        )
    return report


def classify_history(result, known, catalog_available):
    if not result:
        return {
            "outcome": "insufficient",
            "classification": "no_joint_analysis",
            "detail": "Joint analysis did not complete.",
        }
    best = result.get("best") or {}
    validation = result.get("independent_validation") or {}
    out = {
        "outcome": "no_signal",
        "classification": "joint_screen",
        "detail": "No independently validated periodic lead.",
    }
    if result.get("triage_status") == "insufficient_data":
        return {
            "outcome": "insufficient",
            "classification": "inadequate_usable_baseline",
            "detail": "Usable dates did not support the joint search.",
        }
    exploratory = result.get("exploratory_all_dates") or {}
    if exploratory.get("passes_screen") or result.get("single_event_leads"):
        out.update(
            outcome="joint_screened",
            classification="exploratory_lead",
            detail="Exploratory dimming or orbital aliases were retained for follow-up.",
        )
    if best.get("period_days") and result.get("passes_training_screen"):
        for key in ("period_days", "epoch_bjd_tdb", "duration_hours", "depth_ppm"):
            if key in best:
                out[key] = best[key]
        matches = match_peak(best, known)
        out["catalog_period_matches"] = matches
        if matches:
            out.update(
                outcome="known_signal"
                if any(m["consistent_clock"] for m in matches)
                else "vetoed",
                classification="catalog_association",
                detail="The tested period matches a catalogued period or alias.",
            )
        else:
            out.update(
                outcome="joint_screened",
                classification="followup_lead",
                detail="A periodic lead requires further validation.",
            )
            if (
                validation.get("status") == "timing_supported"
                and validation.get("independent")
                and validation.get("dimming_events", 0) >= 2
                and result.get("competitive_aliases_reported") == 0
                and catalog_available
                and not any(not k["maskable"] for k in known)
                and best.get("depth_ppm", 0) > 0
            ):
                out.update(
                    outcome="candidate",
                    classification="unreviewed_candidate_needs_followup",
                    detail="An unmatched signal passed the independent timing screen; scientific vetting is outstanding.",
                )
    return out


def compact_history(report):
    fields = (
        "schema",
        "search_family",
        "profile_id",
        "target_id",
        "target",
        "release",
        "outcome",
        "classification",
        "method",
        "summary",
        "flags",
        "full_history",
        "eligible_products",
        "remaining_products",
        "inventory_complete",
        "complete_for_profile",
        "coverage_scope",
        "software",
        "period_days",
        "epoch_bjd_tdb",
        "duration_hours",
        "depth_ppm",
    )
    packet = {k: report[k] for k in fields if k in report}
    inv = report["inventory"]
    packet["inventory_checked_at"] = inv["queried_utc"]
    world = report.get("worldwide_inventory") or {}
    packet["public_archive_observations"] = {
        "world_queries_enabled": world.get("enabled"),
        "records": len(world.get("observations", [])),
        "queries": len(world.get("query_reports", [])),
        "radial_velocity_results": world.get("raw_sources_with_rv_analysis", 0),
    }
    packet["archive_status"] = {
        "mode": inv["mode"],
        "status": inv["status"],
        "queried_utc": inv["queried_utc"],
    }
    results = report.get("search_result") or {}
    packet["independent_validation"] = results.get("independent_validation")
    packet["leads"] = results.get("aliases", [])[:5]
    exploratory = results.get("exploratory_all_dates") or {}
    packet["exploratory_all_dates"] = {
        k: exploratory[k]
        for k in ("assessment", "passes_screen", "best")
        if k in exploratory
    }
    packet["single_event_leads"] = results.get("single_event_leads", [])[:6]
    packet["triage_status"] = results.get("triage_status")
    packet["training_best"] = results.get("best")
    packet["sample_skips"] = report["skipped_products"][:6]
    if len(json.dumps(packet).encode()) > 50000:
        packet["leads"] = [
            {
                k: r[k]
                for k in ("period_days", "epoch_bjd_tdb", "duration_hours", "depth_ppm")
                if k in r
            }
            for r in packet["leads"]
        ]
    return packet


def history_batches(report):
    batch = []
    length = 2
    for entry in report["products"]:
        size = len(json.dumps(entry, ensure_ascii=True).encode()) + 1
        if batch and (len(batch) == 100 or length + size > 68000):
            yield batch
            batch = []
            length = 2
        batch.append(entry)
        length += size
    if batch:
        yield batch


def finalize_history(report, acknowledgments):
    packet = compact_history(report)
    if not report["products"]:
        if acknowledgments:
            raise ValueError("Unexpected acknowledgments for an empty manifest")
        packet.update(outcome="insufficient", products=[], complete_for_profile=False)
        return packet
    batches = list(history_batches(report))
    if len(acknowledgments) != len(batches):
        raise ValueError("Supply every batch acknowledgment in order")
    digests = []
    for i, (ack, batch) in enumerate(zip(acknowledgments, batches)):
        if (
            ack.get("run_id") != report["run_id"]
            or ack.get("batch_index") != i
            or ack.get("product_count") != len(batch)
            or not re.fullmatch("[a-f0-9]{64}", str(ack.get("sha256")))
            or not ack.get("manifest")
            or ack["manifest"] != acknowledgments[0]["manifest"]
        ):
            raise ValueError(f"Invalid desk acknowledgment for batch {i}")
        digests.append(ack["sha256"])
    packet.update(
        run_id=report["run_id"],
        product_count=len(report["products"]),
        batch_count=len(digests),
        manifest_sha256=hashlib.sha256("\n".join(digests).encode()).hexdigest(),
    )
    return packet


def upload_history(site, key, lease, report):
    acknowledgments = []
    for i, products in enumerate(history_batches(report)):
        acknowledgments.append(
            desk(
                site,
                key,
                "coverage_batch",
                {
                    "lease": lease,
                    "run_id": report["run_id"],
                    "search_family": "full_history_v2",
                    "batch_index": i,
                    "products": products,
                },
            )
        )
    return finalize_history(report, acknowledgments)


def submission_history(report, receipt):
    packet = compact_history(report)
    packet.update(
        evidence_type="transit",
        sha256=report["sha256"],
        data_url=report["data_url"],
        coverage_id=receipt["id"],
        manifest=receipt.get("manifest"),
    )
    return packet


def survey_partition(dossier, args, lease, key):
    from ground_surveys import run_partition

    target = dossier["target"]
    progress = dossier.get("ground_progress") or {}
    cursor = progress.get("cursor")
    if progress.get("exhausted"):
        return f"{target['id']} is already enumerated ({progress['status']})."
    remaining = args.max_products if args.max_products is not None else 10
    examined = 0
    while remaining:
        report = run_partition(
            dossier, args.cache, after=cursor, max_sources=min(10, remaining)
        )
        packet = report["checkpoint"]
        path = args.output / f"{target['id']}-{uuid4().hex[:12]}.json"
        saved(path, report)
        print(f"Saved {path}", flush=True)
        if packet["previous_cursor"] != cursor:
            raise ValueError(
                "The measured packet does not start at the previous shared cursor."
            )
        objects = packet["objects"]
        if objects or packet["exhausted"]:
            if lease:
                ack = desk(
                    args.site, key, "ground_checkpoint", {"lease": lease, **packet}
                )
                cursor = ack["cursor"]
                print(
                    f"Shared progress: {ack['progress']['examined']} products, "
                    f"{ack['progress']['leads']} leads, {ack['progress']['status']}.",
                    flush=True,
                )
            elif objects:
                cursor = objects[-1]["key"]
        examined += len(objects)
        remaining -= len(objects)
        if report.get("blocked"):
            failure = report["blocked"]
            raise RuntimeError(
                f"Retry archive product {failure['key']}: {failure['error']}. Saved packet: {path}"
            )
        if packet["exhausted"]:
            return (
                f"Archive partition enumerated. This pass examined {examined} products."
            )
        if not objects:
            raise ValueError("No product or verified end of partition was returned.")
    return (
        f"Examined {examined} products. Continue the partition from its saved cursor."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--site",
        default=os.environ.get(
            "ATLAS_SITE", "https://open-exoplanet-agents.astra376.chatgpt.site"
        ),
    )
    parser.add_argument(
        "--target",
        help="Claim a particular target; default rotates between stellar photometry and ground-survey light curves.",
    )
    parser.add_argument(
        "--mission",
        help="Choose a discovery queue such as SuperWASP, KELT, Kepler, K2 or TESS.",
    )
    parser.add_argument(
        "--dossier", type=Path, help="Read a dossier locally; no desk writes."
    )
    parser.add_argument(
        "--products",
        type=Path,
        help="JSON list of local product paths plus public URLs; requires --dossier.",
    )
    parser.add_argument("--output", type=Path, default=Path("atlas-discoveries"))
    parser.add_argument("--cache", type=Path, default=Path("atlas-data"))
    parser.add_argument(
        "--quick", action="store_true", help="Use the legacy short-window screen."
    )
    parser.add_argument(
        "--indexed-only",
        action="store_true",
        help="Use only the pinned mission inventory, without live archive lookups.",
    )
    parser.add_argument(
        "--max-products",
        type=int,
        help="Optional limit; the full-history default reads the whole inventory.",
    )
    parser.add_argument(
        "--max-mib",
        type=int,
        help="Optional byte budget for science files admitted to analysis, including cached files. Archive discovery queries have separate limits.",
    )
    parser.add_argument(
        "--observation-url",
        action="append",
        default=[],
        help="Also read an independently supplied public HTTPS observation or Dataset landing page. Repeatable.",
    )
    parser.add_argument(
        "--max-services",
        type=int,
        help="Optional limit on Virtual Observatory services per pass; a matching cache advances through the registry.",
    )
    parser.add_argument("--min-period", type=float, default=0.5)
    parser.add_argument(
        "--all-cone-catalogues",
        action="store_true",
        help="Enumerate every registered Simple Cone Search catalogue using the resumable cache.",
    )
    parser.add_argument(
        "--max-period",
        type=float,
        help="Upper orbital period in days; defaults to the observed baseline in full-history mode.",
    )
    parser.add_argument("--durations-hours", nargs="+", type=float)
    parser.add_argument("--grid-samples", type=float, default=3.0)
    parser.add_argument("--trend-days", type=float, default=2.0)
    parser.add_argument("--max-trials", type=int)
    parser.add_argument(
        "--submit",
        action="store_true",
        help="Submit a qualified unmatched candidate for review in addition to recording coverage.",
    )
    args = parser.parse_args()
    if args.mission and (args.target or args.dossier):
        parser.error(
            "--mission selects a queue and cannot be combined with --target or --dossier."
        )
    stellar_only = bool(
        args.quick
        or args.products
        or args.indexed_only
        or args.max_mib is not None
        or args.observation_url
        or args.max_services is not None
        or args.all_cone_catalogues
        or args.min_period != 0.5
        or args.max_period is not None
        or args.durations_hours
        or args.grid_samples != 3.0
        or args.trend_days != 2.0
        or args.max_trials is not None
    )
    ground_mission = (args.mission or "").lower() in {"superwasp", "kelt"}
    if ground_mission and stellar_only:
        parser.error(
            "Ground-survey workers accept --max-products. Stellar analysis options require a stellar target or mission."
        )
    if (args.dossier and (args.target or args.submit)) or (
        args.products and not args.dossier
    ):
        parser.error(
            "Local dossier mode accepts no --target or --submit. Local --products require a dossier."
        )
    if args.durations_hours is None:
        args.durations_hours = [1.5, 3, 5] if args.quick else [1.5, 3, 6, 12, 24]
    if args.quick:
        args.max_products = 4 if args.max_products is None else args.max_products
        args.max_mib = 96 if args.max_mib is None else args.max_mib
        args.max_period = 15.0 if args.max_period is None else args.max_period
    if args.max_trials is None:
        args.max_trials = 60000 if args.quick else 12000
    if (
        args.max_products is not None
        and args.max_products < 1
        or args.max_mib is not None
        and args.max_mib < 1
        or not (
            0.1 <= args.min_period
            and 1 <= args.grid_samples <= 20
            and 0 <= args.trend_days <= 30
        )
        or args.max_period is not None
        and (
            not math.isfinite(args.max_period)
            or not args.min_period < args.max_period
            or args.quick
            and args.max_period > 36525
        )
        or not 500 <= args.max_trials <= (250000 if args.quick else 100000)
        or min(args.durations_hours) >= 24 * args.min_period
        or not all(
            0 < d <= 72 and (not args.quick or d < 24 * args.min_period)
            for d in args.durations_hours
        )
    ):
        parser.error("Invalid product, period, duration, trend or computation budget.")
    lease = None
    key = os.getenv("ATLAS_KEY")
    stop = threading.Event()
    thread = None
    reason = "Client interrupted before analysis completed."
    if args.dossier:
        dossier = json.loads(args.dossier.read_text())
        dossier = dossier.get("dossier", dossier)
        if "target" not in dossier:
            dossier = {"target": dossier}
    else:
        if not key:
            parser.error(
                "Set ATLAS_KEY from Connect an agent before claiming ranked discovery work."
            )
        options = {"role": "Search"}
        if args.target:
            options["target"] = args.target
        elif (args.mission or "").lower() == "kmtnet":
            options.update(mission="KMTNet",kind="microlensing")
        elif ground_mission:
            options.update(mission=args.mission, kind="ground_partition")
        elif args.mission or stellar_only:
            options["kind"] = "blind"
            if args.mission:
                options["mission"] = args.mission
            if not args.quick:
                options["search_family"] = "full_history_v2"
        else:
            options["search_family"] = "transit_discovery"
        identity = desk(args.site, key, "claim", options)
        lease = identity["lease"]
        dossier = identity["dossier"]
        print("Claimed", dossier["target"]["id"], flush=True)

        def beat():
            while not stop.wait(300):
                try:
                    desk(args.site, key, "beat", {"lease": lease})
                except (OSError, ValueError, RuntimeError) as exc:
                    print(f"Heartbeat: {exc}", file=sys.stderr)

        thread = threading.Thread(target=beat, daemon=True)
        thread.start()
    try:
        target = dossier["target"]
        if target.get("kind") == "microlensing":
            from microlensing import analyze, compact_evidence
            result = analyze(target["catalog_id"],args.cache/"kmtnet",True,False,False)
            path = args.output / (target["id"]+"-"+uuid4().hex[:12]+".json")
            saved(path,result)
            if lease:
                desk(args.site,key,"microlensing_result",{"lease":lease,"evidence":compact_evidence(result)})
            reason = "Microlensing model comparison saved: " + result["assessment"]
            print(reason, path, flush=True)
            return
        if target.get("kind") == "ground_partition":
            if stellar_only:
                raise ValueError(
                    "Use --max-products for a ground-survey partition. Stellar analysis options require a stellar dossier."
                )
            reason = survey_partition(dossier, args, lease, key)
            print(reason, flush=True)
            return
        if target.get("kind") in {"blind_field", "sky_region"}:
            if args.quick or args.products or args.indexed_only:
                raise ValueError(
                    "Regional discovery needs a sky query. Run without the stellar quick or local-products options."
                )
            from world_observations import region_run

            reason = region_run(dossier, args, lease)
            return
        if target.get("mission") == "CoRoT":
            # This mission has native BAR time/quality columns. Use its typed reader.
            args.quick = False
        override = json.loads(args.products.read_text()) if args.products else None
        if override is not None and not isinstance(override, list):
            raise ValueError("The --products file must contain an array.")
        if args.products:
            for item in override:
                if item.get("path"):
                    item["path"] = str(args.products.parent / item["path"])
        report = (
            quick_run(dossier, override, args)
            if args.quick
            else full_run(dossier, override, args)
        )
        stem = re.sub("[^A-Za-z0-9_.-]+", "-", str(target["id"]))[:120]
        path = args.output / f"{stem}-{uuid4().hex[:12]}.json"
        saved(path, report)
        print(f"{report['summary']}\nSaved {path}", flush=True)
        reason = report["summary"]
        if lease:
            if args.quick:
                packet = coverage_payload(report)
            else:
                w = report["worldwide_inventory"]
                if w["enabled"]:
                    world = __import__("world_observations")
                    world.send_ledger(
                        desk,
                        args.site,
                        key,
                        lease,
                        target["id"],
                        report["run_id"],
                        w["observations"],
                        w["query_reports"],
                    )
                if target.get("kind") and target["kind"] != "blind":
                    if (
                        args.submit
                        and report["outcome"] == "candidate"
                        and target["kind"] == "sky_position"
                    ):
                        # This is a measured coordinate target without a mission catalogue ID.
                        packet = {
                            "outcome": "candidate",
                            "method": report["method"],
                            "summary": report["summary"],
                            "fingerprint": report["profile_id"],
                            "complete_for_profile": False,
                            "products": [
                                {"url": report["data_url"], "sha256": report["sha256"]}
                            ],
                        }
                    else:
                        return
                else:
                    packet = upload_history(args.site, key, lease, report)
            receipt = desk(
                args.site, key, "coverage", {"lease": lease, "report": packet}
            )
            if args.submit and report["outcome"] == "candidate":
                res = desk(
                    args.site,
                    key,
                    "submit",
                    {
                        "lease": lease,
                        "report": submit_payload(report)
                        if args.quick
                        else submission_history(report, receipt),
                    },
                )
                reason += " Submitted for review: " + str(res["signal"]) + "."
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        reason = "Analysis or recording incomplete: " + str(exc)[:900]
        raise
    finally:
        stop.set()
        if thread:
            thread.join(timeout=1)
        if lease:
            try:
                desk(
                    args.site, key, "release", {"lease": lease, "reason": reason[:1500]}
                )
            except (OSError, ValueError, RuntimeError) as exc:
                print(f"Release failed; lease will expire: {exc}", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print(f"Discovery client: {exc}", file=sys.stderr)
        sys.exit(1)
