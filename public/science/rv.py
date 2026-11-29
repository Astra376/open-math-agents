#!/usr/bin/env python3
"""Weighted sinusoidal radial-velocity period search with per-instrument offsets."""
import argparse
import csv
import hashlib
import io
import json
import math
import platform
import sys
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import numpy as np

CONTROL_URL = "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv?-source=J/A%2bA/646/A159/table1&-out.max=unlimited"
CONTROL_DOI = "https://doi.org/10.26093/cds/vizier.36460159"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load(source, is_control):
    text = source.decode("utf-8-sig")
    if is_control:
        lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
        if not lines or lines[0].split("\t") != ["BJD", "RV", "RVr", "e_RV", "Set"]:
            raise ValueError("Expected the Scandariato et al. 51 Peg TSV column header.")
        if lines[1].split("\t")[:4] != ["d", "m/s", "m/s", "m/s"]:
            raise ValueError("Expected velocities and errors in m/s, reduced BJD in days.")
        rows = []
        for line in lines[3:]:
            t, rv, rvr, sigma, group = [v.strip() for v in line.split("\t")]
            if bool(rv) == bool(rvr):
                raise ValueError("Expected exactly one absolute or relative RV column per measurement.")
            rows.append((float(t) + 2400000, float(rv or rvr), float(sigma), group))
    else:
        reader = csv.DictReader(io.StringIO(text))
        expected = {"time_bjd_tdb", "rv_ms", "rv_err_ms", "instrument"}
        if not expected.issubset(reader.fieldnames or []):
            raise ValueError("CSV needs time_bjd_tdb, rv_ms, rv_err_ms and instrument columns.")
        rows = [(float(r["time_bjd_tdb"]), float(r["rv_ms"]), float(r["rv_err_ms"]), r["instrument"].strip())
                for r in reader]
    if len(rows) < 6:
        raise ValueError("At least six measured velocities are required.")
    t, rv, sigma, group = zip(*rows)
    t, rv, sigma = np.array(t), np.array(rv), np.array(sigma)
    if (not np.all(np.isfinite([t, rv, sigma])) or np.any(sigma <= 0)
            or np.any(t < 2e6) or np.any(t > 3e6) or any(not g or len(g) > 80 for g in group)):
        raise ValueError("Invalid BJD TDB epochs, velocities, instrument/epoch tags or positive uncertainties.")
    return t, rv, sigma, np.array(group)


def solve(t, y, err, group, min_period, max_period, sampling, max_trials):
    names, codes = np.unique(group, return_inverse=True)
    if len(t) - len(names) < 5:
        raise ValueError("Too few independent measurements after fitting instrument offsets.")
    weights = 1.0 / err**2
    weight_sums = np.bincount(codes, weights)
    rv_means = np.bincount(codes, weights * y) / weight_sums
    yc = y - rv_means[codes]
    null_chi2 = float(np.sum(weights * yc**2))
    if null_chi2 <= 0:
        raise ValueError("Velocity is constant within each instrument group.")
    time0 = float(np.min(t))
    angle = (t - time0) * (2 * np.pi)
    span = float(np.ptp(t))
    if span <= 0:
        raise ValueError("The observation times have zero span.")
    if not 0 < min_period < max_period or max_period > span:
        raise ValueError("Require 0 < minimum period < maximum period <= observation span.")
    lo, hi = 1 / max_period, 1 / min_period
    count = max(3, math.ceil((hi - lo) * span * sampling) + 1)
    if count > max_trials:
        raise ValueError(f"{count} trials exceed --max-trials. Narrow the period range or explicitly increase the limit.")
    groups = [np.flatnonzero(codes == j) for j in range(len(names))]

    def power(f):
        # Project both the data and sinusoidal basis off the per-instrument intercepts
        # before solving the 2x2 weighted normal equations at each trial frequency.
        phase = f[:, None] * angle
        c, s = np.cos(phase), np.sin(phase)
        for inds, total in zip(groups, weight_sums):
            w = weights[inds] / total
            c[:, inds] -= np.sum(c[:, inds] * w, axis=1)[:, None]
            s[:, inds] -= np.sum(s[:, inds] * w, axis=1)[:, None]
        cc = np.sum(c * c * weights, axis=1)
        ss = np.sum(s * s * weights, axis=1)
        cs = np.sum(c * s * weights, axis=1)
        cy = np.sum(c * (weights * yc), axis=1)
        sy = np.sum(s * (weights * yc), axis=1)
        det = cc * ss - cs**2
        valid = (det > 1e-12 * cc * ss) & (det > np.finfo(float).tiny)
        delta = np.full(len(f), -np.inf)
        delta[valid] = ((ss * cy**2 + cc * sy**2 - 2 * cs * cy * sy)[valid]) / det[valid]
        return delta

    frequencies = np.linspace(lo, hi, count)
    # Hold at most roughly 250k elements per search matrix for typical light RV tables.
    batch = max(1, min(256, 250000 // len(t)))
    improvements = np.concatenate([power(frequencies[i:i + batch]) for i in range(0, count, batch)])
    if not np.any(np.isfinite(improvements)):
        raise ValueError("All trial fits were rank deficient.")
    ix = int(np.argmax(improvements))
    freq = frequencies[ix]
    step = frequencies[1] - frequencies[0]
    for _ in range(3):
        refined = np.linspace(max(lo, freq - step), min(hi, freq + step), 33)
        freq = refined[int(np.argmax(power(refined)))]
        step = refined[1] - refined[0]
    # Refit the selected model directly to obtain all coefficients and formal covariance.
    design = np.column_stack([codes == k for k in range(len(names))] +
                             [np.cos(angle * freq), np.sin(angle * freq)])
    weighted = design / err[:, None]
    beta, _, rank, _ = np.linalg.lstsq(weighted, y / err, rcond=None)
    if rank != weighted.shape[1]:
        raise ValueError("Selected model is rank deficient.")
    resid = y - design @ beta
    chi2 = float(np.sum((resid / err)**2))
    cov = np.linalg.inv(weighted.T @ weighted)
    amplitude = float(np.hypot(*beta[-2:]))
    grad = beta[-2:] / amplitude if amplitude > 0 else None
    conditional_sigma = float(np.sqrt(grad @ cov[-2:, -2:] @ grad)) if grad is not None else None
    instruments = []
    for i, (name, inds) in enumerate(zip(names, groups)):
        instruments.append({"instrument_or_epoch": str(name), "measurements": int(len(inds)),
                            "offset_ms": float(beta[i]), "weighted_rms_ms": float(np.sqrt(
                                np.average(resid[inds]**2, weights=weights[inds]))),
                            "median_reported_uncertainty_ms": float(np.median(err[inds]))})
    return {"period_days": float(1 / freq), "semi_amplitude_ms": amplitude,
            "conditional_amplitude_error_ms": conditional_sigma,
            "observations": len(t), "baseline_days": span, "instruments": instruments,
            "fit": {"time_origin_bjd_tdb": time0, "cos_coefficient_ms": float(beta[-2]),
                    "sin_coefficient_ms": float(beta[-1]), "null_chi2": null_chi2, "model_chi2": chi2,
                    "fractional_chi2_reduction": (null_chi2 - chi2) / null_chi2,
                    "reduced_chi2_conditional_on_period": chi2 / (len(y) - len(names) - 2),
                    "residual_degrees_of_freedom_conditional_on_period": int(len(y) - len(names) - 2)},
            "grid": {"min_period_days": min_period, "max_period_days": max_period, "frequencies": count,
                     "samples_per_inverse_baseline": sampling, "frequency_refinement": "three local grids of 33"}}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--control-51peg", action="store_true", help="Fetch published VizieR table J/A+A/646/A159")
    group.add_argument("--csv", type=Path, help="Target-specific CSV in the documented units")
    p.add_argument("--saved-control", type=Path, help="Use exact previously downloaded control bytes")
    p.add_argument("--save-input", type=Path, help="Save the original source bytes for a rerun")
    p.add_argument("--target", help="Target identifier for a CSV")
    p.add_argument("--data-url", help="Public HTTPS source of the exact CSV")
    p.add_argument("--min-period", type=float, default=1)
    p.add_argument("--max-period", type=float, default=30)
    p.add_argument("--sampling", type=int, default=8)
    p.add_argument("--max-trials", type=int, default=300000)
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    try:
        if not all(math.isfinite(n) for n in (args.min_period, args.max_period)) or args.sampling < 2:
            raise ValueError("Supply finite period bounds and at least two samples per inverse baseline.")
        if args.control_51peg:
            if args.target or args.data_url:
                raise ValueError("The 51 Peg control defines its own target and source.")
            target, url = "51 Peg", CONTROL_URL
            if args.saved_control:
                source = args.saved_control.read_bytes()
            else:
                req = Request(url, headers={"User-Agent": "Exoplanet-RV-Research/1"})
                with urlopen(req, timeout=60) as response:
                    source = response.read()
        else:
            if args.saved_control or not args.target or not args.data_url:
                raise ValueError("A CSV needs --target and --data-url.")
            target, url = args.target, args.data_url
            link = urlparse(url)
            if link.scheme != "https" or not link.hostname or link.username or link.password:
                raise ValueError("The data URL must use HTTPS and contain no credentials.")
            source = args.csv.read_bytes()
        arrays = load(source, args.control_51peg)
        if args.save_input:
            args.save_input.write_bytes(source)
        t, rv, err, instrument = arrays
        measured_bytes = "".join(f"{tt:.10f}\t{vv:.10f}\t{ee:.10f}\t{ii}\n"
                                 for tt, vv, ee, ii in sorted(zip(t, rv, err, instrument))).encode()
        fit = solve(*arrays, args.min_period, args.max_period, args.sampling, args.max_trials)
        report = {"schema": "radial-velocity-search/1", "evidence_type": "radial_velocity",
                  "status": "search_peak", "target": target, **fit, "data_url": url, "sha256": sha(source),
                  "canonical_measurements_sha256": sha(measured_bytes),
                  "method": "Weighted floating-mean sinusoidal periodogram with one offset per instrument/epoch",
                  "summary": (f"Strongest tested sinusoid at {fit['period_days']:.7g} d, semi-amplitude "
                              f"{fit['semi_amplitude_ms']:.5g} m/s over {len(t)} measured RVs. "
                              "No false-alarm probability or planetary disposition assigned."),
                  "units": {"time": "BJD TDB days", "velocity": "m/s", "measurement_uncertainty": "m/s"},
                  "weighting": "inverse variance from supplied one-sigma uncertainties; no fitted excess jitter",
                  "software": {"python": platform.python_version(), "numpy": np.__version__,
                               "script_sha256": sha(Path(__file__).read_bytes())}}
        if args.control_51peg:
            report["source_citation"] = "Scandariato et al. (2021), A&A 646, A159, Table 1 (VizieR)"
            report["catalogue_doi"] = CONTROL_DOI
            report["control_context"] = "Recovery of the known 51 Peg b periodic signal"
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        if args.output:
            args.output.write_text(encoded, encoding="utf-8")
        else:
            sys.stdout.write(encoded)
    except (OSError, ValueError, np.linalg.LinAlgError) as exc:
        p.exit(1, f"RV search failed: {exc}\n")


if __name__ == "__main__":
    main()
