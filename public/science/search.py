#!/usr/bin/env python3
"""Search calibrated light curves for a periodic box-shaped dimming."""
import argparse
import csv
import hashlib
import importlib.metadata
import json
import math
import re
import sys
from pathlib import Path
from urllib.parse import urlencode, urlparse

import numpy as np
from astropy.io import fits
from astropy.timeseries import BoxLeastSquares

OFFSETS = {"bjd_tdb": 0, "btjd": 2457000, "bkjd": 2454833}
MISSIONS = {"TIC": ("TESS", "SPOC", "sector"), "KIC": ("Kepler", "Kepler", "quarter"),
            "EPIC": ("K2", "K2", "campaign")}


def file_hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def target_id(text):
    match = re.fullmatch(r"\s*(TIC|KIC|EPIC)[\s-]*([1-9][0-9]*)\s*", text, re.I)
    if not match:
        raise ValueError("Use a TIC, KIC or EPIC target identifier, including its prefix.")
    return f"{match[1].upper()} {int(match[2])}"


def public_url(url):
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or len(url) > 2048:
        raise ValueError("Supply an HTTPS data product URL without credentials.")
    return url


def mast_products(args):
    import lightkurve as lk
    from astroquery.mast import Observations

    target = target_id(args.mast)
    mission, author, segment_key = MISSIONS[target.split()[0]]
    if args.mast_uri:
        if args.list or args.index is not None or args.segment is not None or args.exptime is not None:
            raise ValueError("Use exact --mast-uri products or search and select by index.")
        records = [(uri, uri.rsplit("/", 1)[-1], mission) for uri in args.mast_uri]
    else:
        options = {segment_key: args.segment} if args.segment is not None else {}
        results = lk.search_lightcurve(target, mission=mission, author=author, exptime=args.exptime, **options)
        if len(results) == 0:
            raise ValueError(f"No {author} target light curves matched. Try a different segment or public local file.")
        records = [(str(row["dataURI"]), str(row["productFilename"]), str(row["mission"])) for row in results.table]
    entries = []
    for index, (uri, filename, obs_mission) in enumerate(records):
        if (not re.fullmatch(r"mast:[A-Za-z0-9_./-]+", uri) or ".." in uri.split("/") or
                not re.fullmatch(r"[A-Za-z0-9_.-]+\.fits(?:\.gz)?", filename, re.I)):
            raise ValueError("Unexpected public MAST identifier or FITS product name.")
        url = "https://mast.stsci.edu/api/v0.1/Download/file?" + urlencode({"uri": uri})
        entries.append({"index": index, "uri": uri, "data_url": url, "filename": filename,
                        "mission": obs_mission, "target": target})
        if not args.mast_uri:
            entries[-1]["author"] = author
    if args.list:
        print(json.dumps(entries, indent=2))
        return []
    indices = list(range(len(entries))) if args.mast_uri else (args.index or [0])
    if any(i < 0 or i >= len(entries) for i in indices):
        raise ValueError("The requested product index was not in the list. Inspect --list first.")
    from tempfile import TemporaryDirectory

    args.cache.mkdir(parents=True, exist_ok=True)
    sources = []
    for index in indices:
        entry = entries[index]
        key = hashlib.sha256(entry["uri"].encode()).hexdigest()[:16]
        path = args.cache / (key + "-" + entry["filename"])
        if not path.exists():
            with TemporaryDirectory(dir=args.cache) as tmp:
                partial = Path(tmp) / entry["filename"]
                status, message, url = Observations.download_file(entry["uri"], local_path=str(partial), cache=False, verbose=False)
                if status != "COMPLETE" or not partial.is_file():
                    raise ValueError(f"MAST download failed for {entry['uri']}: {message}")
                with fits.open(partial) as hdus:
                    hdus.verify("exception")
                partial.replace(path)
        sources.append((path, entry))
    return sources


def fits_series(path, flux_name):
    with fits.open(path, memmap=False) as hdus:
        table = next((h for h in hdus if isinstance(h, fits.BinTableHDU)
                      and "TIME" in h.columns.names and flux_name in h.columns.names), None)
        if table is None:
            raise ValueError(f"{path.name} lacks TIME and {flux_name} in a binary table.")
        meta = {**dict(hdus[0].header), **dict(table.header)}
        unit = str(meta.get("TIMEUNIT", table.columns["TIME"].unit or "")).strip().lower()
        if str(meta.get("TIMESYS", "")).upper() != "TDB" or unit not in {"d", "day", "days"}:
            raise ValueError("FITS input must specify TDB times in days. Convert it explicitly first.")
        if not any(key in meta for key in ("BJDREFI", "BJDREFF", "BJDREF")):
            raise ValueError("No barycentric Julian date reference in FITS header.")
        reference = (float(meta["BJDREF"]) if "BJDREF" in meta
                     else float(meta.get("BJDREFI", 0)) + float(meta.get("BJDREFF", 0)))
        time = np.array(table.data["TIME"], dtype=float) + reference + float(meta.get("TIMEZERO", 0))
        names = set(table.columns.names)
        quality = next((name for name in ("QUALITY", "SAP_QUALITY", "QFLAG") if name in names), None)
        errcol = flux_name + "_ERR"
        series = (time, np.array(table.data[flux_name], dtype=float),
                  np.array(table.data[errcol], dtype=float) if errcol in names else None,
                  np.array(table.data[quality]) if quality else None)
        target = None
        if meta.get("TICID"):
            target = target_id(f"TIC {meta['TICID']}")
        elif meta.get("KEPLERID"):
            k2 = "CAMPAIGN" in meta or str(meta.get("MISSION", "")).upper() == "K2"
            target = target_id(f"{'EPIC' if k2 else 'KIC'} {meta['KEPLERID']}")
        elif meta.get("EPICID"):
            target = target_id(f"EPIC {meta['EPICID']}")
        else:
            try:
                target = target_id(str(meta.get("OBJECT", "")))
            except ValueError:
                pass
        exposure = meta.get("TIMEDEL")
        if exposure is not None:
            try:
                exposure = float(exposure)
            except (ValueError, TypeError):
                exposure = None
        return series, {"exposure_days": exposure, "header_target": target, "flux_column": flux_name, "quality_column": quality,
                        "bjd_reference": reference, "timezero": float(meta.get("TIMEZERO", 0)),
                        "sector": meta.get("SECTOR"), "quarter": meta.get("QUARTER"),
                        "campaign": meta.get("CAMPAIGN")}


def csv_series(path, time_format):
    if not time_format:
        raise ValueError("CSV requires --csv-time bjd_tdb, btjd or bkjd.")
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        names = reader.fieldnames or []
        if "time" not in names or "flux" not in names:
            raise ValueError("CSV requires time and flux columns, with optional flux_err and quality.")
        columns = {col: [] for col in ("time", "flux", "flux_err", "quality") if col in names}
        for row in reader:
            for name, values in columns.items():
                values.append(float(row[name]) if row[name] and row[name].strip() else np.nan)
    raw = {col: np.asarray(values, dtype=float) for col, values in columns.items()}
    return (raw["time"] + OFFSETS[time_format], raw["flux"], raw.get("flux_err"), raw.get("quality")), {
        "header_target": None, "flux_column": "flux", "quality_column": "quality" if "quality" in raw else None,
        "bjd_reference": OFFSETS[time_format], "input_time_format": time_format}


def prepare(series, trend_days, minimum_rows=30):
    time, flux, error, quality = series
    mask = np.isfinite(time) & np.isfinite(flux)
    if quality is not None:
        mask &= quality == 0
    if error is not None:
        mask &= np.isfinite(error) & (error > 0)
    order = np.argsort(time[mask])
    t, f = time[mask][order], flux[mask][order]
    if len(t) < minimum_rows or np.any(np.diff(t) <= 0):
        raise ValueError(f"Each product needs at least {minimum_rows} usable, distinct cadences.")
    if np.min(t) < 2_000_000 or np.max(t) > 3_000_000:
        raise ValueError("BJD dates are outside the expected range. Check the declared time convention.")
    trend = np.full(len(t), np.median(f))
    if trend_days:
        # Break at long gaps, so an instrumental jump is not fitted across an observing gap.
        breaks = np.flatnonzero(np.diff(t) > trend_days) + 1
        for idx in np.split(np.arange(len(t)), breaks):
            tt, ff = t[idx], f[idx]
            bins = np.floor((tt - tt[0]) / trend_days).astype(int)
            groups = np.split(np.arange(len(tt)), np.flatnonzero(np.diff(bins)) + 1)
            centers = [np.median(tt[g]) for g in groups]
            medians = [np.median(ff[g]) for g in groups]
            trend[idx] = np.interp(tt, centers, medians)
    if np.any(trend <= 0):
        raise ValueError("Input must be positive-baseline linear brightness, not magnitude or zero-centred residuals.")
    y = f / trend
    if error is None:
        # Adjacent first differences estimate the single-cadence white-noise scale.
        delta_t = np.diff(t)
        diffs = np.diff(y)[delta_t < 4 * np.median(delta_t)]
        sigma = np.median(np.abs(diffs - np.median(diffs))) / (0.67448975 * np.sqrt(2))
        if not np.isfinite(sigma) or sigma <= 0:
            raise ValueError("A positive noise estimate or valid flux_err is required.")
        dy = np.full(len(y), sigma)
        errors = "first-difference MAD per product"
    else:
        dy = error[mask][order] / trend
        errors = "supplied flux errors"
    return t, y, dy, {"rows_read": len(time), "rows_used": len(t), "start_bjd_tdb": t[0],
                      "end_bjd_tdb": t[-1], "noise_weight": errors}


def finite(value):
    return float(value) if np.isfinite(value) else None


def search(t, y, dy, args):
    # Offset before fitting to preserve numerical precision.
    origin = float(t[0])
    rel = t - origin
    baseline = rel[-1]
    low, high = args.min_period, min(args.max_period, baseline / 2)
    durations = np.asarray(sorted(set(args.durations_hours)), dtype=float) / 24
    if not (0 < low < high) or np.any(durations <= 0) or np.max(durations) >= low:
        raise ValueError("Require positive durations shorter than the shortest period, and two cycles in the baseline.")
    n = max(2, 1 + math.ceil(math.log(high / low) / math.log1p(float(durations.min()) /
                                                               (baseline * args.grid_samples))))
    if n > args.max_trials:
        raise ValueError(f"This baseline needs {n:,} trials. Narrow the period window or raise --max-trials intentionally.")
    periods = np.geomspace(low, high, n)
    bls = BoxLeastSquares(rel, y, dy)
    best = None
    for i in range(0, n, 512):
        result = bls.power(periods[i:i + 512], durations, objective="likelihood", method="fast", oversample=10)
        valid = np.isfinite(result.power) & np.isfinite(result.depth) & (result.depth > 0)
        if not np.any(valid):
            continue
        k = np.argmax(np.where(valid, result.power, -np.inf))
        if best is None or result.power[k] > best[0]:
            best = (result.power[k], result.period[k], result.duration[k], result.transit_time[k],
                    result.depth[k], result.depth_snr[k])
    if best is None:
        raise ValueError("No finite, positive-depth trial was available.")
    _, period, duration, mid, depth, snr = best
    stats = bls.compute_stats(period, duration, mid)
    counts = stats["per_transit_count"]
    observed = np.where(counts > 0)[0]
    events = [{"epoch_bjd_tdb": round(float(origin + stats["transit_times"][i]), 7),
               "in_transit_cadences": int(counts[i])} for i in observed[:64]]
    depths = {name + "_ppm": [finite(x * 1e6) for x in stats[name]]
              for name in ("depth", "depth_odd", "depth_even", "depth_phased", "depth_half")}
    return {"period_days": float(period), "epoch_bjd_tdb": float(mid + origin),
            "depth_ppm": float(depth * 1e6), "duration_hours": float(duration * 24),
            "model_snr": finite(snr), "diagnostics": {"depth_and_formal_error": depths,
            "harmonic_delta_log_likelihood": finite(stats["harmonic_delta_log_likelihood"]),
            "events_with_any_samples": len(observed), "events_with_at_least_3_cadences": int(np.sum(counts >= 3)),
            "events": events, "event_list_truncated": len(observed) > len(events)},
            "grid": {"minimum_period_days": low, "maximum_period_days": high, "log_period_trials": n,
                     "duration_trials_hours": list(durations * 24), "grid_samples": args.grid_samples,
                     "phase_oversample": 10, "baseline_days": float(baseline)}}


def run(args):
    float_opts = [args.min_period, args.max_period, args.trend_days, args.grid_samples, *args.durations_hours]
    if not all(math.isfinite(x) for x in float_opts) or args.trend_days < 0 or args.grid_samples < 1:
        raise ValueError("Invalid period, duration, trend or grid options.")
    if args.mast:
        if args.source_uri or args.target:
            raise ValueError("--source-uri and --target apply to local files only.")
        sources = mast_products(args)
        if args.list:
            return
        claimed = target_id(args.mast)
    else:
        if args.list or args.mast_uri or args.index is not None or args.segment is not None or args.exptime is not None:
            raise ValueError("MAST selection options apply only to --mast.")
        urls = args.source_uri or [None] * len(args.input)
        if len(urls) != len(args.input):
            raise ValueError("Supply one --source-uri per input, in the same order.")
        sources = [(p, {"filename": p.name, "data_url": public_url(u) if u else None}) for p, u in zip(args.input, urls)]
        claimed = target_id(args.target) if args.target else None
    if len(sources) > 64:
        raise ValueError("Select up to 64 disjoint products per report.")
    segments = []
    products = []
    identities = set()
    for path, product in sources:
        is_csv = path.suffix.lower() == ".csv"
        raw, meta = csv_series(path, args.csv_time) if is_csv else fits_series(path, args.flux_column.upper())
        if args.mast_uri and not meta["header_target"]:
            raise ValueError("Exact-product mode needs a target identifier in each FITS header.")
        if meta["header_target"]:
            identities.add(meta["header_target"])
        t, y, dy, reduction = prepare(raw, args.trend_days)
        products.append({**product, **meta, **reduction, "sha256": file_hash(path)})
        segments.append((t, y, dy))
    if len(identities | ({claimed} if claimed else set())) > 1:
        raise ValueError("Different target identifiers in query or product headers. Check the selected files.")
    segments.sort(key=lambda item: item[0][0])
    if any(left[0][-1] >= right[0][0] for left, right in zip(segments, segments[1:])):
        raise ValueError("Products overlap in time. Analyse alternate reductions/cadences in separate reports.")
    t, y, dy = [np.concatenate(values) for values in zip(*segments)]
    output = search(t, y, dy, args)
    p, d = output["period_days"], output["depth_ppm"]
    versions = {pkg: importlib.metadata.version(pkg) for pkg in ("astropy", "numpy")}
    if args.mast:
        versions.update({pkg: importlib.metadata.version(pkg) for pkg in ("lightkurve", "astroquery")})
    report = {"schema": "transit-search/1", "status": "search_peak", **output,
              "target": claimed or next(iter(identities), None), "data_url": products[0]["data_url"],
              "sha256": products[0]["sha256"], "products": products,
              "method": f"Astropy {versions['astropy']} BoxLeastSquares, weighted likelihood",
              "summary": f"Strongest tested box-shaped dip at {p:.6g} d, depth {d:.6g} ppm, "
                         f"with samples in {output['diagnostics']['events_with_any_samples']} predicted events. "
                         "The search has no calibrated false-alarm probability or planet disposition.",
              "processing": {"trend_bin_days": args.trend_days, "quality": "zero flags only when provided",
                             "script_sha256": file_hash(Path(__file__)), "versions": versions},
              "checks_outstanding": ["catalogue and ephemeris matching", "independent data recovery",
                                     "pixel-level and neighbour checks", "false-positive and false-alarm assessment"]}
    encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if len(encoded.encode()) > 60000:
        raise ValueError("Report exceeds 60 KB. Split products into independent observation groups.")
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    else:
        sys.stdout.write(encoded)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--mast", help="TIC, KIC or EPIC identifier")
    group.add_argument("--input", type=Path, nargs="+", help="One or more disjoint local light curves")
    p.add_argument("--mast-uri", action="append", help="Exact public MAST product ID, skips archive listing")
    p.add_argument("--list", action="store_true", help="List matching MAST products and indices")
    p.add_argument("--segment", type=int, help="TESS sector, Kepler quarter or K2 campaign")
    p.add_argument("--exptime", type=float, help="MAST exposure duration in seconds")
    p.add_argument("--index", nargs="+", type=int, help="Product indices from --list; default 0")
    p.add_argument("--cache", type=Path, default=Path("mast-cache"))
    p.add_argument("--target", help="Optional target ID for local files, checked against available FITS headers")
    p.add_argument("--csv-time", choices=OFFSETS)
    p.add_argument("--source-uri", action="append", help="Public HTTPS product URL for each local file, in order")
    p.add_argument("--flux-column", default="PDCSAP_FLUX", help="FITS flux column")
    p.add_argument("--min-period", type=float, default=0.5)
    p.add_argument("--max-period", type=float, default=15)
    p.add_argument("--durations-hours", nargs="+", type=float, default=[1.5, 3, 5])
    p.add_argument("--trend-days", type=float, default=2, help="Median trend bin in days; 0 uses one median per product")
    p.add_argument("--grid-samples", type=float, default=3, help="Samples per minimum-duration timing drift")
    p.add_argument("--max-trials", type=int, default=100_000)
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    try:
        run(args)
    except (ValueError, OSError, RuntimeError) as exc:
        p.exit(1, f"Search failed: {exc}\n")


if __name__ == "__main__":
    main()
