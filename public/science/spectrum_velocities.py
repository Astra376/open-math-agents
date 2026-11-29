#!/usr/bin/env python3
"""Measure relative velocities in original GAVO FEROS 1.52-m object-fibre spectra."""

import argparse
import csv
import hashlib
import json
import re
from pathlib import Path

import numpy as np
import world_observations as world
from astropy import units as u
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.io import fits
from astropy.time import Time
from astropy.utils import iers
from scipy.interpolate import CubicSpline
from scipy.ndimage import gaussian_filter1d
from scipy.optimize import minimize_scalar

C = 299792458.0
STEP_MS = 1400.0
# Fixed, disjoint metal-line windows below the strong red telluric bands.
STAR = [
    (a, a + 55)
    for a in (
        4450,
        4525,
        4630,
        4725,
        4900,
        4980,
        5055,
        5130,
        5230,
        5310,
        5400,
        5480,
        5560,
        5640,
        6030,
        6110,
    )
]
# Oxygen A and B bands move with the observatory and test the archive wavelength frame.
AIR = [(6867, 6882), (6883, 6898), (7596, 7615), (7620, 7640), (7642, 7662)]
ORIGINAL = re.compile(
    r"https://dc\.g-vo\.org(?::443)?/getproduct/feros/data/(f[0-9]+1\.fits)(\.vot)?$"
)
SITE = EarthLocation.from_geodetic((-70 - 44 / 60) * u.deg, -29.25 * u.deg, 2400 * u.m)
iers.conf.auto_download = False


def mad(a):
    a = np.asarray(a)
    return float(1.4826 * np.median(np.abs(a - np.median(a))))


def identity(text):
    return re.sub("[^a-z0-9]+", "", str(text).lower())


def originals(records):
    groups = {}
    for record in records:
        url = str(record.get("url") or record.get("access_url") or "")
        m = ORIGINAL.fullmatch(url)
        if m:
            source = "https://dc.g-vo.org/getproduct/feros/data/" + m[1]
            groups.setdefault(source, set()).add(url)
    return {url: sorted(values) for url, values in sorted(groups.items())}


def read_records(path):
    if path.is_dir():
        files = sorted(path.glob("batch-*.json"))
        if not files:
            raise ValueError(
                "The directory must contain batch-*.json observation packets"
            )
    else:
        files = [path]
    rows = []
    for f in files:
        data = json.loads(f.read_text())
        page = (
            data
            if isinstance(data, list)
            else data.get("records", data.get("items", data.get("observations")))
        )
        if not isinstance(page, list):
            raise TypeError(f"Expected an array of observation records in {f}")
        rows.extend(page)
    return rows


def inspect_header(h, coord, aliases):
    if (h.get("INSTRUME"), h.get("OBSERVAT"), h.get("TELESCOP"), h.get("EXPTYPE")) != (
        "FEROS",
        "ESO-LASILLA",
        "ESO-1.52",
        "SCIENCE",
    ):
        raise ValueError(
            "Incompatible instrument, telescope, observatory or exposure type"
        )
    name = h.get("CIDENT") or h.get("OBJECT")
    # Encoder coordinates in these legacy headers can differ from the J2000
    # catalogue coordinates by arcminutes. Use them only as a contradiction
    # check in addition to a strict catalogue name match.
    sep = coord.separation(SkyCoord(float(h["RA"]), float(h["DEC"]), unit="deg")).arcmin
    if identity(name) not in aliases or not np.isfinite(sep) or sep > 5:
        raise ValueError(f"FITS target/pointing mismatch: {name!r}, {sep:.2f} arcmin")
    if h.get("CTYPE1", "").strip().upper() != "WAVELENGTH" or h.get("NAXIS") != 1:
        raise ValueError("Expected a linear merged FEROS wavelength axis")
    if not 3500 <= h["CRVAL1"] <= 3600 or not 0.029 <= h["CDELT1"] <= 0.031:
        raise ValueError("Unexpected FEROS air-wavelength scale in angstroms")
    history = "\n".join(h.get("HISTORY", []))
    bary = re.search(r"'BARY_CORR'[^\n]*\n\s*([+-]?[\d.]+(?:E[+-]?\d+)?)", history)
    if not bary:
        raise ValueError("Missing MIDAS BARY_CORR descriptor")
    correction = 1000 * float(bary[1])  # FEROS descriptor in km/s
    start = float(h["MJD-OBS"])
    exposure = float(h["EXPTIME"])
    seconds = float(h["TM-START"])
    offset = ((start % 1 * 86400 - seconds + 43200) % 86400) - 43200
    if abs(offset) > 2 or not 0 < exposure < 7200 or not abs(correction) < 35000:
        raise ValueError(
            "Contradictory start epoch, integration time or archived correction"
        )
    return {
        "fits_target": str(name).strip(),
        "pointing_distance_arcmin": float(sep),
        "mjd_utc_start": start,
        "exposure_seconds": exposure,
        "fibre_mode": h.get("F_MODE"),
        "archived_barycentric_ms": correction,
    }


def read_bands(file, windows):
    with fits.open(file, memmap=False) as hdus:
        h, flux = hdus[0].header, np.asarray(hdus[0].data, dtype=float)
    wave = h["CRVAL1"] + (1 + np.arange(len(flux)) - h["CRPIX1"]) * h["CDELT1"]
    bands = []
    for lo, hi in windows:
        grid = np.exp(np.arange(np.log(lo), np.log(hi), STEP_MS / C))
        y = np.interp(grid, wave, flux, left=np.nan, right=np.nan)
        valid = np.isfinite(y) & (y > 0)
        if valid.mean() < 0.995:
            bands.append(None)
            continue
        y[~valid] = np.interp(grid[~valid], grid[valid], y[valid])
        y = np.minimum(y, np.quantile(y, 0.998))
        continuum = gaussian_filter1d(y, 32, mode="nearest")
        bands.append(y / continuum - 1)
    return bands


def shift_one(template, observed):
    """Logarithmic wavelength shift, positive when observed lines are redder."""
    if template is None or observed is None:
        return None
    margin = 36
    x = np.arange(len(template), dtype=float)
    inner = x[margin:-margin]
    y = observed[margin:-margin]
    y = y - np.mean(y)
    if not len(y) or np.std(y) < 0.005 or np.std(template) < 0.005:
        return None

    def correlation(z):
        z = z - z.mean()
        norm = np.linalg.norm(z) * np.linalg.norm(y)
        return float(z @ y / norm) if norm > 0 else -1.0

    lags = range(-margin + 2, margin - 1)
    start = max(
        lags,
        key=lambda lag: correlation(
            template[margin - lag : len(template) - margin - lag]
        ),
    )
    if abs(start) >= margin - 2:
        return None
    interp = CubicSpline(x, template)
    best = minimize_scalar(
        lambda lag: -correlation(interp(inner - lag)),
        bounds=(start - 1, start + 1),
        method="bounded",
    )
    if not best.success or not np.isfinite(best.fun) or -best.fun < 0.65:
        return None
    return float(best.x * STEP_MS)


def combine(shifts, minimum):
    vals = np.array([v for v in shifts if v is not None and np.isfinite(v)])
    if len(vals) < minimum:
        raise ValueError("Too few correlated, usable wavelength intervals")
    center = np.median(vals)
    vals = vals[np.abs(vals - center) <= max(4 * mad(vals), 80)]
    if len(vals) < minimum:
        raise ValueError("Wavelength intervals disagree")
    return float(np.median(vals)), mad(vals), len(vals)


def log_factor(v):
    return C * np.log1p(np.asarray(v) / C)


def timing(rows, coord):
    mid = [r["mjd_utc_start"] + r["exposure_seconds"] / 172800 for r in rows]
    t = Time(mid, format="mjd", scale="utc", location=SITE)
    corr = coord.radial_velocity_correction(obstime=t).to_value(u.m / u.s)
    bjd = (t.tdb + t.light_travel_time(coord)).jd
    for r, vc, jd in zip(rows, corr, bjd):
        r.update(recomputed_barycentric_ms=float(vc), time_bjd_tdb=float(jd))


def fit_rows(items, coord, aliases, cache):
    accepted, excluded, files = [], [], {}
    for url, reps in items.items():
        source = {"url": url, "representations": reps}
        try:
            path = world.fetch(url, cache, 8 * 1024**2)
            source["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            head = fits.getheader(path)
            obs = inspect_header(head, coord, aliases)
            accepted.append({**source, **obs})
            files[url] = path
        except (ValueError, OSError, KeyError) as e:
            excluded.append({**source, "reason": str(e)})
    if len(accepted) < 4:
        raise ValueError("At least four eligible object-fibre exposures are needed")
    accepted.sort(key=lambda r: (r["mjd_utc_start"], r["url"]))
    timing(accepted, coord)
    # Choose a deterministic actual exposure near the middle of the season
    # with at least median integration time and complete stellar bands.
    t0 = np.median([r["mjd_utc_start"] for r in accepted])
    min_exp = np.median([r["exposure_seconds"] for r in accepted])
    for reference in sorted(
        (r for r in accepted if r["exposure_seconds"] >= min_exp),
        key=lambda r: (abs(r["mjd_utc_start"] - t0), r["url"]),
    ):
        template = read_bands(files[reference["url"]], STAR + AIR)
        if all(x is not None and np.std(x) > 0.005 for x in template):
            break
    else:
        raise ValueError("No suitable reference exposure")
    rows = []
    for row in accepted:
        try:
            bands = read_bands(files[row["url"]], STAR + AIR)
            shifts = [shift_one(a, b) for a, b in zip(template, bands)]
            star, scat, m = combine(shifts[: len(STAR)], 9)
            air, air_scat, n = combine(shifts[len(STAR) :], 3)
            if row["url"] == reference["url"]:
                # The template defines zero velocity; discard interpolation roundoff.
                star, air = 0.0, 0.0
            archive_delta = float(
                log_factor(row["archived_barycentric_ms"])
                - log_factor(reference["archived_barycentric_ms"])
            )
            new_delta = float(
                log_factor(row["recomputed_barycentric_ms"])
                - log_factor(reference["recomputed_barycentric_ms"])
            )
            rows.append(
                {
                    **row,
                    "reference": row["url"] == reference["url"],
                    "stellar_shift_ms": star,
                    "stellar_region_scatter_ms": scat,
                    "stellar_regions": m,
                    "telluric_shift_ms": air,
                    "telluric_region_scatter_ms": air_scat,
                    "telluric_regions": n,
                    "archived_correction_change_ms": archive_delta,
                    "telluric_residual_ms": air - archive_delta,
                    "drs_recorrected_ms": star - archive_delta + new_delta,
                    "telluric_anchored_ms": star - air + new_delta,
                    "internal_stellar_error_ms": 1.2533 * scat / np.sqrt(m),
                    "internal_telluric_error_ms": 1.2533 * air_scat / np.sqrt(n),
                }
            )
        except (ValueError, OSError) as exc:
            excluded.append({**row, "reason": str(exc)})
    return rows, excluded, reference["url"]


def validate_series(rows):
    """Check the wavelength frame using atmospheric lines before enabling a search."""
    nonref = [r for r in rows if not r["reference"]]
    for row in rows:
        flags = []
        if abs(row["archived_barycentric_ms"] - row["recomputed_barycentric_ms"]) > 500:
            flags.append(
                "archived and recomputed Earth-motion corrections differ by more than 500 m/s"
            )
        if abs(row["telluric_residual_ms"]) > 1500:
            flags.append(
                "atmospheric shift fails the archive wavelength-frame check by more than 1500 m/s"
            )
        if row["telluric_region_scatter_ms"] > 700:
            flags.append("atmospheric bands disagree by more than 700 m/s")
        row["quality_flags"] = flags
    checked = [r for r in nonref if not r["quality_flags"]]
    span = (
        float(np.ptp([r["archived_correction_change_ms"] for r in checked]))
        if checked
        else 0
    )
    # A single best-fitting line at one Earth velocity cannot distinguish a
    # topocentric axis from a barycentric one. Require leverage and agreement.
    slope = None
    if span >= 8000 and len(checked) >= 5:
        x = np.array([r["archived_correction_change_ms"] for r in checked])
        y = np.array([r["telluric_shift_ms"] for r in checked])
        slope = float(np.polyfit(x, y, 1)[0])
    passed = bool(slope is not None and 0.88 < slope < 1.12)
    exposed = []
    for row in rows:
        row["eligible_for_screen"] = (
            passed and not row["quality_flags"] and not row["reference"]
        )
        if row["eligible_for_screen"]:
            exposed.append(row)
    return exposed, {
        "pass": passed,
        "well_conditioned_nonreference_exposures": len(checked),
        "archived_correction_span_ms": span,
        "observed_vs_expected_telluric_slope": slope,
    }


def nightly_series(rows):
    from collections import defaultdict

    nights = defaultdict(list)
    for r in rows:
        night = int(np.floor(r["mjd_utc_start"] - 0.5))
        nights[night].append(r)
    # Same-night scatter estimates repeatability. Retain it in each night
    # even with many visits, since the instrumental drift is correlated.
    offsets = [
        r["telluric_anchored_ms"] - np.median([o["telluric_anchored_ms"] for o in g])
        for g in nights.values()
        if len(g) >= 3
        for r in g
    ]
    repeatability = mad(offsets) if offsets else None
    for r in rows:
        r["rv_ms"] = r["telluric_anchored_ms"]
        r["rv_err_ms"] = max(
            1,
            float(
                np.hypot(
                    r["internal_stellar_error_ms"], r["internal_telluric_error_ms"]
                )
            ),
            repeatability or 0,
        )
        r["instrument"] = "FEROS-1.52m-atmospheric-reference"
    nightly = []
    for night, g in sorted(nights.items()):
        # A night is a sampling unit across all object-fibre modes. Adopt the
        # median stellar velocity and keep a per-exposure uncertainty floor.
        v = [r["rv_ms"] for r in g]
        nightly.append(
            {
                "night_utc_noon_mjd": night + 0.5,
                "time_bjd_tdb": float(np.median([r["time_bjd_tdb"] for r in g])),
                "rv_ms": float(np.median(v)),
                "rv_err_ms": max(
                    float(np.median([r["rv_err_ms"] for r in g])),
                    mad(v),
                    repeatability or 0,
                ),
                "instrument": g[0]["instrument"],
                "exposures": len(g),
            }
        )
    return nightly, repeatability


def time_screen(nights):
    import rv

    if len(nights) < 8:
        return {"status": "insufficient_independent_nights"}
    t, y, err = (
        np.array([n[k] for n in nights]) for k in ("time_bjd_tdb", "rv_ms", "rv_err_ms")
    )
    span = float(t.max() - t.min())
    if span <= 4:
        return {"status": "insufficient_observing_span"}
    try:
        fit = rv.solve(
            t,
            y,
            err,
            np.array([n["instrument"] for n in nights]),
            2,
            span / 2,
            12,
            20000,
        )
    except ValueError as exc:
        return {"status": "period_search_unavailable", "detail": str(exc)}
    return {
        "status": "exploratory_nightly_sinusoid",
        "independent_observing_nights": len(nights),
        "fit": fit,
        "assessment": "A periodogram maximum is expected even for noise. No calibrated detection significance, activity vetting, independent instrument confirmation or known-signal subtraction is supplied. No candidate is nominated.",
    }


def write_csv(path, rows):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["time_bjd_tdb", "rv_ms", "rv_err_ms", "instrument"],
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def reduce(records, name, aliases, ra, dec, output, cache):
    items = originals(records)
    rows, excluded, ref = fit_rows(
        items,
        SkyCoord(ra, dec, unit="deg"),
        {identity(a) for a in [name, *aliases]},
        cache,
    )
    available, frame = validate_series(rows)
    nights, repeat = nightly_series(available)
    known = {
        "schema": "feros-relative-velocities/1",
        "target": name,
        "ra_icrs_deg": ra,
        "dec_icrs_deg": dec,
        "accepted_fits_aliases": [name, *aliases],
        "representation_count": sum(map(len, items.values())),
        "supplied_records": len(records),
        "original_fits_count": len(items),
        "measured_exposures": len(rows),
        "screened_exposures": len(available),
        "independent_nights": len(nights),
        "reference_url": ref,
        "reference_sha256": next((r["sha256"] for r in rows if r["reference"]), None),
        "velocities": "Differential optical radial velocities against one FEROS object-fibre exposure, expressed as c times the difference of logarithmic Doppler factors, in m/s. The convention assigns the reference exposure zero.",
        "method": "Cross-correlate continuum-normalized spectra on a 1400 m/s logarithmic grid. Refine subpixel offsets by cubic interpolation and aggregate disjoint windows using a clipped median. Subtract the simultaneous atmospheric O2 displacement and add the relative mid-exposure barycentric velocity correction. The alternate column removes the archived MIDAS correction from the stellar displacement and applies the modern correction instead.",
        "uncertainty": "Screening weights combine the internal stellar and atmospheric region errors, floored at robust same-night repeatability when measurable. Nightly weights retain per-exposure errors and measured within-night scatter. Shared-template errors, atmospheric winds, chromatic offsets and unmeasured night-to-night systematics are not included. No absolute velocity or precision-planet calibration is claimed.",
        "time": "FITS MJD-OBS agrees with TM-START, in UTC. Use start plus half of EXPTIME; convert to BJD TDB with astropy and the built-in solar-system ephemeris. Observatory coordinates are approximate for La Silla; no photon-weighted midpoints are available.",
        "la_silla": {
            "longitude_deg": -70 - 44 / 60,
            "latitude_deg": -29.25,
            "height_m": 2400,
        },
        "wavelength_frame_check": frame,
        "same_night_repeatability_ms": repeat,
        "drift_limit": "The input merged spectra are object fibre 1. Simultaneous ThAr comparison fibre 2 products were not supplied; atmospheric lines give an empirical common-mode drift reference. Verify any trend using independent calibrated epochs.",
        "selection": "Eligible exposures require agreement between the archive corrections, atmospheric lines and recomputed barycentric corrections. The reference exposure and failed quality checks do not enter the period search. Input date range is unrestricted.",
        "stellar_windows_angstrom": STAR,
        "telluric_windows_angstrom": AIR,
        "calibration_references": [
            "https://www.eso.org/sci/facilities/lasilla/instruments/feros/doc/manual/FEROSII-UserManual-1.4.pdf",
            "https://www.eso.org/sci/publications/messenger/archive/no.102-dec00/messenger-no102.pdf",
            "https://doi.org/10.1093/mnras/stv1144",
            "https://www.eso.org/sci/facilities/lasilla/site/aboutls.html",
        ],
        "archive_credit": "FEROS Consortium and European Southern Observatory. Kaufer et al. (1999), The Messenger 95, 8. Heidelberg/GAVO public FEROS collection.",
        "archive_reference": "https://dc.g-vo.org/feros/q/ssa/info",
        "code_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "software": {
            "numpy": np.__version__,
            "astropy": __import__("astropy").__version__,
            "scipy": __import__("scipy").__version__,
        },
        "velocity_span_days": float(np.ptp([r["time_bjd_tdb"] for r in available]))
        if available
        else 0,
        "diagnostic_periodogram": time_screen(nights),
    }
    if identity(name) in {"tauceti", "taucet"}:
        known["target_reference"] = (
            "https://exoplanetarchive.ipac.caltech.edu/overview/HR_509"
        )
    output.mkdir(parents=True, exist_ok=True)
    prefix = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not prefix:
        raise ValueError("A target name is required")
    known["input_manifest"] = f"{prefix}-inputs.json"
    known["reproduce_args"] = [
        "python",
        "spectrum_velocities.py",
        "--records",
        known["input_manifest"],
        "--target",
        name,
        *(v for a in aliases for v in ("--alias", a)),
        "--ra",
        str(ra),
        "--dec",
        str(dec),
        "--output",
        "feros-results",
    ]
    write_json(
        output / known["input_manifest"],
        {"records": [{"url": u} for us in items.values() for u in us]},
    )
    write_json(output / f"{prefix}-summary.json", known)
    write_json(
        output / f"{prefix}-velocities.json",
        {
            "summary": known,
            "measurements": rows,
            "excluded": excluded,
            "independent_nights": nights,
        },
    )
    write_csv(output / f"{prefix}-velocities.csv", available)
    write_csv(output / f"{prefix}-nightly.csv", nights)
    return known


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--records",
        required=True,
        type=Path,
        help="JSON array, archive report, or folder of public desk batch-*.json packets",
    )
    p.add_argument("--target", required=True)
    p.add_argument(
        "--alias",
        action="append",
        default=[],
        help="Verified FITS object catalogue alias; repeat as needed",
    )
    p.add_argument("--ra", required=True, type=float, help="ICRS degrees")
    p.add_argument("--dec", required=True, type=float, help="ICRS degrees")
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--cache", type=Path, default=Path("feros-cache"))
    args = p.parse_args()
    summary = reduce(
        read_records(args.records),
        args.target,
        args.alias,
        args.ra,
        args.dec,
        args.output,
        args.cache,
    )
    print(
        json.dumps(
            {
                k: summary[k]
                for k in (
                    "target",
                    "representation_count",
                    "original_fits_count",
                    "measured_exposures",
                    "screened_exposures",
                    "independent_nights",
                    "wavelength_frame_check",
                )
            }
        )
    )


if __name__ == "__main__":
    main()
