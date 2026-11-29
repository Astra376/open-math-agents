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

MISSION = {"TIC": "TESS", "KIC": "Kepler", "EPIC": "K2"}
META = {"TESS": "sector", "Kepler": "quarter", "K2": "campaign"}
DAY_OFFSETS = {"bjd_tdb": 0.0, "bjdtdb": 0.0, "btjd": 2457000.0, "bkjd": 2454833.0}
ALLOWED_HOSTS = {
    "archive.stsci.edu",
    "mast.stsci.edu",
    "stpubdata.s3.amazonaws.com",
    "stpubdata.s3.us-east-1.amazonaws.com",
}


def archive_url(value):
    if not isinstance(value, str):
        raise TypeError("An archive product needs its source URL or MAST URI.")
    if value.startswith("mast:"):
        if not re.fullmatch(r"mast:[A-Za-z0-9_./-]+", value) or ".." in value.split(
            "/"
        ):
            raise ValueError("Unsupported MAST data URI.")
        return "https://mast.stsci.edu/api/v0.1/Download/file?" + parse.urlencode(
            {"uri": value}
        )
    u = parse.urlsplit(value)
    if (
        u.scheme not in {"http", "https"}
        or u.hostname not in ALLOWED_HOSTS
        or u.port not in {None, 443}
        or u.username
        or u.password
    ):
        raise ValueError(
            "This client downloads only explicitly supported public MAST observation products."
        )
    return parse.urlunsplit(("https", u.netloc, u.path, u.query, ""))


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


def target_identifier(target):
    for key in ("catalog_id", "name", "id"):
        try:
            return transit.target_id(str(target.get(key) or ""))
        except ValueError:
            pass
    raise ValueError("No supported TIC, KIC or EPIC identifier in the target dossier.")


def product_filename(url):
    u = parse.urlsplit(url)
    uri = parse.parse_qs(u.query).get("uri", [u.path])[0]
    return uri.rsplit("/", 1)[-1]


def segment_of(product):
    if product.get("segment") is not None:
        return int(product["segment"])
    m = re.search(
        r"(?:-s(\d{4})-|-c(\d+)[_-])", product_filename(product["url"]), re.IGNORECASE
    )
    if m:
        return int(m[1] or m[2])
    return None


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


def download(product, cache, byte_limit, offline):
    url = product["url"]
    if offline and product.get("path"):
        path = Path(product["path"])
        if not path.is_file():
            raise ValueError(f"Product file does not exist: {path}")
        if path.stat().st_size > byte_limit:
            raise ValueError("Product exceeds configured download budget.")
        return path
    if offline:
        raise ValueError(
            "Local-only analysis needs a path and public URL for every product."
        )
    key = hashlib.sha256(url.encode()).hexdigest()[:20]
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / (key + "-" + product_filename(url))
    if path.is_file() and path.stat().st_size <= byte_limit:
        return path
    tmp = path.with_name(path.name + "." + uuid4().hex + ".part")
    written = 0
    try:
        with request.urlopen(url, timeout=65) as src, tmp.open("xb") as dest:
            archive_url(src.geturl())
            while True:
                chunk = src.read(65536)
                if not chunk:
                    break
                written += len(chunk)
                if written > byte_limit:
                    raise ValueError("Product exceeds configured download budget.")
                dest.write(chunk)
        with fits.open(tmp) as hdus:
            hdus.verify("exception")
        os.replace(tmp, path)
        return path
    finally:
        tmp.unlink(missing_ok=True)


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
        help="Claim a particular desk target; default asks for the next ranked blind field.",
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
    parser.add_argument("--max-products", type=int, default=4)
    parser.add_argument("--max-mib", type=int, default=96)
    parser.add_argument("--min-period", type=float, default=0.5)
    parser.add_argument("--max-period", type=float, default=15.0)
    parser.add_argument("--durations-hours", nargs="+", type=float, default=[1.5, 3, 5])
    parser.add_argument("--grid-samples", type=float, default=3.0)
    parser.add_argument("--trend-days", type=float, default=2.0)
    parser.add_argument("--max-trials", type=int, default=60000)
    parser.add_argument(
        "--submit",
        action="store_true",
        help="Submit a qualified unmatched candidate for review in addition to recording coverage.",
    )
    args = parser.parse_args()
    if (args.dossier and (args.target or args.submit)) or (
        args.products and not args.dossier
    ):
        parser.error(
            "Local dossier mode accepts no --target or --submit. Local --products require a dossier."
        )
    if (
        not 1 <= args.max_products <= 12
        or not 1 <= args.max_mib <= 1024
        or not (
            1 <= args.grid_samples <= 20
            and 500 <= args.max_trials <= 250000
            and 0 <= args.trend_days <= 30
            and 0 < args.min_period < args.max_period <= 1000
            and all(0 < d < 24 * args.min_period for d in args.durations_hours)
        )
    ):
        parser.error("Invalid product, grid, duration, trend or byte budget.")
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
        options = (
            {"role": "Search", "target": args.target}
            if args.target
            else {"role": "Search", "kind": "blind"}
        )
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
        override = json.loads(args.products.read_text()) if args.products else None
        if override is not None and not isinstance(override, list):
            raise ValueError("The --products file must contain an array.")
        if args.products:
            for item in override:
                if item.get("path"):
                    item["path"] = str(args.products.parent / item["path"])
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
        stem = re.sub("[^A-Za-z0-9_.-]+", "-", str(target["id"]))[:120]
        path = args.output / f"{stem}-{uuid4().hex[:12]}.json"
        saved(path, report)
        print(f"{report['summary']}\nSaved {path}", flush=True)
        reason = report["summary"]
        if lease:
            desk(
                args.site,
                key,
                "coverage",
                {"lease": lease, "report": coverage_payload(report)},
            )
            if args.submit and report["outcome"] == "candidate":
                res = desk(
                    args.site,
                    key,
                    "submit",
                    {"lease": lease, "report": submit_payload(report)},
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
