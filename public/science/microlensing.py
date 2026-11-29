#!/usr/bin/env python3
"""Model KMTNet event photometry; compare competing explanations on a separate telescope.

python science/microlensing.py --event KMT-2018-BLG-0748 --output fit.json --evidence compact.json
Install numpy and scipy. Install VBMicrolensing==5.7 for finite-source binary-lens fits.
Use --control to add the published Han et al. solution on the named control event.
"""

import argparse
import hashlib
import html
import io
import json
import math
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import urlopen

import numpy as np
from scipy.optimize import least_squares

BASE = "https://kmtnet.kasi.re.kr/~ulens/event"
METHOD = "KMTNet microlensing model comparison v1"
CONTROL = "KMT-2018-BLG-0748"
CITATION = "https://arxiv.org/abs/2007.05204"


def cache_read(url, cache, refresh=False):
    path = Path(cache) / (hashlib.sha256(url.encode()).hexdigest() + ".data")
    if not path.is_file() or refresh:
        path.parent.mkdir(parents=True, exist_ok=True)
        with urlopen(url, timeout=40) as response:
            data = response.read(32 * 1024 * 1024 + 1)
        if len(data) > 32 * 1024 * 1024:
            raise ValueError("Unexpected product size; inspect original URL.")
        if not data:
            raise ValueError("Empty archive response")
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(data)
        os.replace(f.name, path)
    return path.read_bytes()


def target_page(event, cache, refresh):
    m = re.fullmatch(r"KMT-(\d{4})-BLG-(\d{4,5})", event)
    if not m:
        raise ValueError("Expected native KMT-YYYY-BLG-NNNN event ID")
    now = datetime.now(UTC)
    if int(m[1]) > now.year - (1 if now.month >= 7 else 2):
        raise ValueError("Main season remains under KMTNet release policy.")
    url = f"{BASE}/{m[1]}/view.php?event={event}"
    raw = cache_read(url, cache, refresh)
    page = raw.decode("utf-8", errors="replace")
    if not re.search(
        r">\s*(?:<b>)?" + re.escape(event) + r"(?:</b>)?\s*<", page, re.IGNORECASE
    ):
        raise ValueError("Archive page did not identify the requested event")
    values = {}
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.IGNORECASE | re.DOTALL):
        cells = [
            html.unescape(re.sub(r"<[^>]+>", "", x)).strip()
            for x in re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.IGNORECASE | re.DOTALL)
        ]
        if len(cells) >= 2:
            values[cells[-2]] = cells[-1]
    hrefs = re.findall(r"href\s*=\s*['\"]?([^\s'\">]+)", page, re.IGNORECASE)
    kb = "KB" + m[1][-2:] + m[2]
    # Match only native files for this event. Never mix alternative reductions of the same site.
    links = {}
    for h in hrefs:
        hit = re.fullmatch(
            rf"(?:\./)?data/{kb}/(pysis|diapl)/(KMT[ACS]\d*)_I\.(pysis|diapl)",
            h,
            re.IGNORECASE,
        )
        if not hit and m[1] == "2015":
            hit = re.fullmatch(
                rf"(pysis)/{kb}/(KMT[ACS]\d*)_I\.(pysis)", h, re.IGNORECASE
            )
        if hit and hit[1].lower() == hit[3].lower():
            channel = hit[2].upper()
            if channel not in links or hit[1].lower() == "pysis":
                links[channel] = (urljoin(url, h), hit[1].lower())
    if (
        m[1] == "2015"
        and re.fullmatch(r"[A-Z0-9]+", values.get("Field", ""))
        and re.fullmatch(r"\d+", values.get("Star ID", ""))
    ):
        identity = re.escape(values["Field"] + "." + values["Star ID"])
        for h in hrefs:
            dia = re.fullmatch(
                rf"fig/(ctio|saao|sso)/dia\.{identity}\.txt", h, re.IGNORECASE
            )
            if dia:
                channel = {"ctio": "KMTC", "saao": "KMTS", "sso": "KMTA"}[
                    dia[1].lower()
                ]
                if not any(name.startswith(channel) for name in links):
                    links[channel] = (urljoin(url, h), "diapl")
        if "t0" in values and "teff" in values and "u0" in values:
            try:
                values.update(
                    t_0=values["t0"],
                    u_0=values["u0"],
                    t_E=float(values["teff"]) / max(0.02, float(values["u0"])),
                )
            except ValueError:
                pass
    if not links:
        raise ValueError(
            f"No supported native I-band products on {url}; inspect the named event manually."
        )
    return url, hashlib.sha256(raw).hexdigest(), values, links


def time_origin(value):
    """Rebase the archive's full and shortened day numbers to the 2450000 convention."""
    if 2400000 < value < 2500000:
        return 2450000
    if 48000 < value < 90000:
        return 50000
    if 2000 < value < 35000:
        return 0
    raise ValueError("Unrecognized KMT epoch origin")


def parallax_model(full, center, sky):
    """Projected observer displacement about the geocentric tangent at t0 (daily interpolation)."""
    from astropy import units as u
    from astropy.coordinates import SkyCoord, get_body_barycentric_posvel
    from astropy.time import Time

    coord = SkyCoord(*sky, unit=(u.hourangle, u.deg))
    ra, dec = coord.ra.rad, coord.dec.rad
    east = np.array([-np.sin(ra), np.cos(ra), 0.0])
    north = np.array(
        [-np.sin(dec) * np.cos(ra), -np.sin(dec) * np.sin(ra), np.cos(dec)]
    )
    days = np.arange(np.floor(full.min()) - 1, np.ceil(full.max()) + 2.0)

    def eph(t):
        return get_body_barycentric_posvel(
            "earth", Time(t + 2450000.0, format="jd", scale="tdb")
        )

    pos, _ = eph(days)
    p0, v0 = eph(center)
    # The Sun displacement convention is the negative of Earth's.
    dx = -(
        pos.xyz.to_value(u.au)
        - p0.xyz.to_value(u.au)[:, None]
        - v0.xyz.to_value(u.au / u.day)[:, None] * (days - center)
    )
    pn = north @ dx
    pe = east @ dx

    def factory(v):
        def magnification(t):
            n, e = np.interp(t, days, pn), np.interp(t, days, pe)
            tau = (t - v[0]) / v[2] + v[3] * n + v[4] * e
            beta = v[1] + v[3] * e - v[4] * n
            r2 = np.maximum(1e-14, tau * tau + beta * beta)
            return (2 + r2) / np.sqrt(r2 * (r2 + 4))

        return magnification

    return factory


def measurements(channel, url, reduction, raw, year):
    header = raw.splitlines()[0].decode(errors="replace").lower()
    hdr = header.lstrip("#").strip().split()
    if hdr and "hjd" in hdr[0] and "mag" in hdr and "mag_err" in hdr:
        cols = (0, hdr.index("mag"), hdr.index("mag_err"))
        mode = "magnitude"
    elif reduction == "pysis" and year == 2015 and len(hdr) == 3:
        cols = (0, 1, 2)
        mode = "magnitude"
    elif reduction == "diapl" and len(hdr) == 7 and not header.startswith("#"):
        cols = (0, 1, 2)
        mode = "differential_flux"
    else:
        raise ValueError(f"Unknown KMT photometric layout in {url}: {header[:100]}")
    data = np.loadtxt(io.BytesIO(raw), comments="#", ndmin=2, usecols=cols)
    t, mag, err = data.T
    origin = time_origin(np.median(t[np.isfinite(t)]))
    t = t - origin
    keep = np.isfinite(data).all(axis=1) & (err > 0)
    if mode == "magnitude":
        keep &= (mag > 5) & (mag < 32) & (err <= 0.4)
    mask_reason = []
    if year == 2019 and channel[3] == "S":
        keep &= ~((t >= 8640) & (t <= 8670))
        mask_reason.append(
            "Removed SAAO 8640–8670 conservatively: published N-chip warning, chip identity unresolved."
        )
    if year == 2015:
        keep &= ~((t >= 7204) & (t <= 7205))
        if channel[3] == "S":
            keep &= ~((t >= 7192) & (t <= 7200))
        mask_reason.append(
            "Applied published 2015 lunar and SAAO software intervals; other camera artifacts require inspection."
        )
    t, mag, err = t[keep], mag[keep], err[keep]
    order = np.lexsort((err, t))
    t, mag, err = t[order], mag[order], err[order]
    ix = np.r_[True, np.diff(t) != 0] if len(t) else np.array([], dtype=bool)
    t, mag, err = t[ix], mag[ix], err[ix]
    # Relative flux zero point is arbitrary; each file gets its own source and blend flux.
    if mode == "magnitude":
        flux = 10 ** (-0.4 * (mag - 20))
        sigma = flux * (math.log(10) * 0.4) * err
    else:
        flux = mag
        sigma = err
    receipt = {
        "channel": channel,
        "site": channel[3],
        "url": url,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "reduction": reduction,
        "original_rows": len(data),
        "usable": len(t),
        "first": float(t.min()) if len(t) else None,
        "last": float(t.max()) if len(t) else None,
        "native_time_offset_removed": origin,
        "photometry": mode,
        "quality_notes": mask_reason,
    }
    return (t, flux, sigma), receipt


def paczynski(t, t0, u0, te):
    u2 = ((t - t0) / te) ** 2 + u0 * u0
    return (u2 + 2) / np.sqrt(u2 * (u2 + 4))


def nuisance(x, y, e):
    """Profile positive source flux and an unconstrained reference/blend level."""
    w = 1 / e**2
    wx = np.average(x, weights=w)
    wy = np.average(y, weights=w)
    denominator = np.dot(w, (x - wx) ** 2)
    source = (
        max(0.0, float(np.dot(w * (x - wx), y - wy) / denominator))
        if denominator > 1e-14
        else 0.0
    )
    return source, float(wy - source * wx)


def residuals(arr, model):
    t, y, e, ch = arr
    a = model(t) - 1.0
    res = np.empty(len(t))
    for j in np.unique(ch):
        mask = ch == j
        x = a[mask]
        source, b = nuisance(x, y[mask], e[mask])
        res[mask] = (y[mask] - source * x - b) / e[mask]
    return res


def subset(arr, mask):
    return tuple(v[mask] for v in arr)


def robust(r):
    return float(np.sum(5 * np.log1p(r * r / 4)))


def compare_heldout(channels, held, model, t0, te):
    total = 0
    chi = loss = 0.0
    details = []
    for channel, (t, y, e) in channels.items():
        if channel[3] != held:
            continue
        dt = np.abs(t - t0) / te
        wing = (dt > 0.6) & (dt <= 4)
        scored = dt <= 0.6
        if wing.sum() < 8 or scored.sum() < 4:
            continue
        a = model(t) - 1
        if np.ptp(a[wing]) < 0.05:
            continue
        scale, level = nuisance(a[wing], y[wing], e[wing])
        if scale <= 0:
            continue
        residual = (y[scored] - (a[scored] * scale + level)) / e[scored]
        total += len(residual)
        chi += float(residual @ residual)
        loss += robust(residual)
        details.append(
            {
                "channel": channel,
                "wing_points": int(wing.sum()),
                "scored": int(scored.sum()),
            }
        )
    return {
        "chi2": chi if total else None,
        "robust_loss": loss if total else None,
        "n": total,
        "channels": details,
    }


def packed(channels, held):
    arr = [
        (*series, np.full(len(series[0]), i))
        for i, (name, series) in enumerate(channels.items())
        if name[3] != held
    ]
    return tuple(np.concatenate(col) for col in zip(*arr))


def model_comparison(channels, t0, te, u0, grid, use_control, sky=None):
    te = np.clip(te, 0.2, 500)
    u0 = np.clip(u0, 0.005, 2)
    sites = sorted({k[3] for k in channels})
    counts = {
        s: sum(
            np.count_nonzero(abs(t - t0) < 0.6 * te)
            for k, (t, y, e) in channels.items()
            if k[3] == s
        )
        for s in sites
    }
    eligible = [
        s for s in sites if counts[s] >= 6 and sum(counts.values()) - counts[s] >= 10
    ]
    # Prefer SAAO, then SSO or CTIO; coverage only, before using any site residuals.
    held = next((s for s in ("S", "A", "C") if s in eligible), None)
    full = packed(channels, held)
    t, _y, _e, ch = full
    selected = []
    for c in np.unique(ch):
        idx = np.flatnonzero(ch == c)
        for bins, maximum in [
            (abs(t[idx] - t0) <= 1.5 * te, 180),
            (abs(t[idx] - t0) > 1.5 * te, 45),
        ]:
            a = idx[bins]
            selected.extend(
                a[np.linspace(0, len(a) - 1, min(len(a), maximum)).astype(int)]
                if len(a)
                else []
            )
    fitset = subset(full, np.sort(selected).astype(int))

    def pmodel(p):
        return lambda t: paczynski(t, p[0], p[1], p[2])

    lower = [t0 - 2 * te, 0.0005, 0.05]
    upper = [t0 + 2 * te, 4.0, 3000.0]

    def optimize(p, fun, limits, maximum=70):
        return least_squares(
            lambda x: residuals(fitset, fun(x)),
            p,
            bounds=limits,
            loss="soft_l1",
            f_scale=2,
            max_nfev=maximum,
            x_scale="jac",
        ).x

    p = optimize([t0, u0, te], pmodel, (lower, upper))
    center, beta, span = p

    def dmodel(v):
        return lambda t: (
            (paczynski(t, v[0], v[1], v[2]) + v[5] * paczynski(t, v[3], v[4], v[2]))
            / (1 + v[5])
        )

    # Binary-source alternative; shares a timescale and has a positive source flux ratio.
    candidates = [("point_lens", list(p), pmodel(p), False)]
    trials = []
    for shift in [-0.3, 0.15, 0.4]:
        x = optimize(
            [*p, center + shift * span, 0.09, 0.2],
            dmodel,
            ([*lower, t0 - 4 * te, 0.001, 0.001], [*upper, t0 + 4 * te, 3.0, 10.0]),
        )
        trials.append((robust(residuals(fitset, dmodel(x))), x))
    _, x = min(trials, key=lambda r: r[0])
    candidates.append(("binary_source", list(x), dmodel(x), False))
    if sky and span >= 10:
        alltimes = np.concatenate([ts[0] for ts in channels.values()])
        pm = parallax_model(alltimes, center, sky)
        x = optimize([*p, 0.0, 0.0], pm, ([*lower, -3.0, -3.0], [*upper, 3.0, 3.0]), 45)
        candidates.append(("annual_parallax_single_lens", list(x), pm(x), False))
    grid_info = {"available": False, "trials": 0}
    if grid:
        try:
            import VBMicrolensing
        except ImportError:
            grid_info["reason"] = (
                "Install VBMicrolensing==5.7 for the finite-source binary-lens search"
            )
        else:
            engine = VBMicrolensing.VBMicrolensing()
            engine.Tol = 0.002
            table = Path(VBMicrolensing.__file__).parent / "data" / "ESPL.tbl"
            engine.LoadESPLTable(str(table))

            def extended(v):
                return lambda t: np.asarray(
                    engine.ESPLLightCurve(
                        [np.log(v[1]), np.log(v[2]), v[0], np.log(v[3])], t.tolist()
                    )[0]
                )

            x = optimize(
                [*p, max(0.001, min(0.09, p[1]))],
                extended,
                ([*lower, 0.0001], [*upper, 0.25]),
                45,
            )
            candidates.append(
                ("finite_source_single_lens", list(x), extended(x), False)
            )

            def binary(v):
                tpeak, impact, scale, s, q, angle, rho = v
                params = [
                    float(np.log(s)),
                    float(np.log(q)),
                    impact,
                    angle,
                    float(np.log(rho)),
                    float(np.log(scale)),
                    tpeak,
                ]

                def mag(t):
                    result = np.asarray(engine.BinaryLightCurve(params, t.tolist())[0])
                    if np.any(~np.isfinite(result)) or np.any(result < 0.99):
                        raise ValueError("Invalid binary magnification")
                    return result

                return mag

            tgrid = fitset[0]
            subs = []
            for c in np.unique(fitset[3]):
                a = np.flatnonzero(
                    (fitset[3] == c) & (abs(tgrid - center) < 1.3 * span)
                )
                b = np.flatnonzero(
                    (fitset[3] == c) & (abs(tgrid - center) >= 1.3 * span)
                )
                for k, n in [(a, 50), (b, 12)]:
                    if len(k):
                        subs.extend(
                            k[np.linspace(0, len(k) - 1, min(len(k), n)).astype(int)]
                        )
            small = subset(fitset, np.array(sorted(subs), dtype=int))
            trials = []
            for s in [0.7, 0.95, 1.1, 1.45]:
                for q in [0.001, 0.01, 0.1, 0.5]:
                    for a in np.linspace(-np.pi, np.pi, 8, endpoint=False):
                        x = [center, beta, span, s, q, a, 0.003]
                        trials.append((robust(residuals(small, binary(x))), x))
            bounds = (
                [*lower, 0.35, 0.00001, -2 * np.pi, 0.0001],
                [*upper, 3.0, 1.0, 2 * np.pi, 0.1],
            )
            for family, partition in [
                ("binary_lens_low_q_seed", [v for v in trials if v[1][4] <= 0.01]),
                ("binary_lens_high_q_seed", [v for v in trials if v[1][4] > 0.01]),
            ]:
                # Compare both seed families, retaining fully specified final q even when it crosses the initial seed range.
                start = min(partition, key=lambda z: z[0])[1]
                x = optimize(start, binary, bounds, 22)
                candidates.append((family, list(x), binary(x), False))
            grid_info = {
                "available": True,
                "package": getattr(VBMicrolensing, "__version__", "5.7"),
                "trials": len(trials),
                "fixed_grid_rho": 0.003,
                "optimizer_max_nfev_per_seed": 22,
            }
            if use_control:
                # Han et al. 2020 table 2. Test sign conventions on training photometry only.
                geometries = [
                    [8371.901, b * 0.034, 4.38, 0.939, 0.00203, a, 0.01089]
                    for b in [-1, 1]
                    for a in [-0.023, 0.023, np.pi - 0.023, np.pi + 0.023]
                ]
                v = min(geometries, key=lambda v: robust(residuals(fitset, binary(v))))
                candidates.append(("published_control_binary", v, binary(v), True))
    scored = []
    for name, params, model, prior in candidates:
        r = residuals(full, model)
        scored.append(
            {
                "name": name,
                "parameters": params,
                "prior_from_publication": prior,
                "training_chi2": float(r @ r),
                "training_robust_loss": robust(r),
                "heldout": compare_heldout(channels, held, model, center, span),
            }
        )
    primary = scored[0]
    best = min(scored[1:], key=lambda r: r["training_robust_loss"])
    ph, ah = primary["heldout"], best["heldout"]
    valid = ph["n"] and ph["channels"] == ah["channels"]
    delta = ph["chi2"] - ah["chi2"] if valid else None
    comparison = {
        "point_lens_chi2_train": primary["training_chi2"],
        "alternative_chi2_train": best["training_chi2"],
        "delta_chi2_train": primary["training_chi2"] - best["training_chi2"],
        "best_alternative": best["name"],
        "heldout_delta_chi2": delta,
        "heldout_robust_loss_gain": ph["robust_loss"] - ah["robust_loss"]
        if valid
        else None,
        "heldout_site": held,
        "heldout_measurements": ph["n"] if valid else 0,
    }
    return {
        "comparison": comparison,
        "models": scored,
        "binary_grid": grid_info,
        "training_points": len(t),
        "optimizer_points": len(fitset[0]),
        "site_peak_counts": counts,
    }


def analyze(event, cache, binary=True, control=False, refresh=False):
    started = time.perf_counter()
    event = event.upper()
    if control and event != CONTROL:
        raise ValueError("Published control parameters apply only to " + CONTROL)
    url, sha, meta, links = target_page(event, cache, refresh)
    channels = {}
    products = []
    failures = []

    def read(pair):
        k, (u, reduction) = pair
        series, receipt = measurements(
            k, u, reduction, cache_read(u, cache, refresh), int(event[4:8])
        )
        return k, series, receipt

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [(p, pool.submit(read, p)) for p in sorted(links.items())]
        for (k, (u, _)), f in futures:
            try:
                k, series, receipt = f.result()
                receipt["used"] = len(series[0]) >= 20
                products.append(receipt)
                if receipt["used"]:
                    channels[k] = series
            except (ValueError, OSError, IndexError) as e:
                failures.append({"channel": k, "url": u, "reason": str(e)})
    if not channels:
        raise ValueError("No usable curves: " + str(failures))
    try:
        t0, te, u0 = map(float, [meta["t_0"], meta["t_E"], meta["u_0"]])
        t0 -= time_origin(t0)
        if not all(map(math.isfinite, [t0, te, u0])) or te <= 0:
            raise ValueError()
    except (KeyError, ValueError):
        # Native seeds can be missing in early-season pages. Derive an initial peak from the best populated channel.
        t, y, _ = max(channels.values(), key=lambda ts: len(ts[0]))
        t0 = float(np.median(t[y >= np.percentile(y, 99)]))
        te = max(1, min(30, np.ptp(t) / 10))
        u0 = 0.1
    measured = sum(len(v[0]) for v in channels.values())
    if measured < 70:
        raise ValueError("Insufficient measured epochs for model comparison")
    if not any(np.any(np.abs(ts[0] - t0) < 2 * te) for ts in channels.values()):
        raise ValueError("Event epoch and photometry time axes disagree")
    sky = (meta["RA"], meta["Dec"]) if "RA" in meta and "Dec" in meta else None
    results = model_comparison(channels, t0, te, u0, binary, control, sky)
    c = results["comparison"]
    gain = c["heldout_robust_loss_gain"]
    if control:
        assessment = "published_control"
    elif gain is None:
        assessment = "insufficient_independent_coverage"
    elif gain > 12 and c["delta_chi2_train"] > 30 and c["heldout_delta_chi2"] > 0:
        assessment = (
            "independent_observatory_followup"
            if c["best_alternative"].startswith("binary_lens")
            else "check_alternative_explanation"
        )
    else:
        assessment = "no_supported_alternative_in_tested_models"
    report = dict(
        schema="kmt-microlensing/1",
        event=event,
        method=METHOD,
        assessment=assessment,
        measurements=measured,
        products=products,
        failed_products=failures,
        **results,
        event_url=url,
        event_page_sha256=sha,
        software_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        elapsed_seconds=time.perf_counter() - started,
        checked_at=datetime.now(UTC).isoformat(),
        control_reference=CITATION if control else None,
        parameters={
            "point_lens": ["t0", "u0", "tE_days"],
            "annual_parallax_single_lens": ["t0", "u0", "tE_days", "pi_E_N", "pi_E_E"],
            "finite_source_single_lens": ["t0", "u0", "tE_days", "rho"],
            "binary_source": ["t0", "u0", "tE_days", "t02", "u02", "source_flux_ratio"],
            "binary_lens": ["t0", "u0", "tE_days", "s", "q", "alpha_rad", "rho"],
        },
        time="Survey heliocentric dates rebased to HJD minus 2450000. The original numeric offset for each file is recorded. Absolute clock accuracy must be verified before precision timing.",
        selection="One original I-band reduction per site/field. Native magnitude or DIA flux uncertainties, positive source flux and independent source/blend coefficients. Site selected on date coverage before comparing models. Entire site withheld during shape fitting. Only its wings (0.6 to 4 fitted Einstein times) calibrate source/blend amplitudes; central observations score predictions.",
        limitations=[
            "Finite lens grid and local optimization can miss solutions.",
            "Instrument systematics, error renormalization, terrestrial parallax, higher-order parallax beyond the bounded annual check, lens orbital motion, higher multiplicity and color-dependent binary sources require specialist follow-up.",
            "Quoted errors and a heuristic held-out threshold are not a calibrated global false-alarm probability.",
            "Verify prior literature, aliases, neighboring events and higher-quality reductions for each event.",
            "Original event catalogue epoch/geometry guesses can contain observations from all sites; the station holdout is a conditional predictive check.",
        ],
        attribution="Korea Microlensing Telescope Network; cite the event's season page, its acknowledgement and Kim et al. 2016. "
        + BASE,
    )
    return report


def compact_evidence(report):
    full_profile = not report["failed_products"] and report["binary_grid"]["available"]
    return {
        "coverage_profile": "kmt-native-v1" if full_profile else "partial",
        "reducer_sha256": report["software_sha256"],
        **{
            k: report[k]
            for k in (
                "event",
                "method",
                "assessment",
                "measurements",
                "comparison",
                "limitations",
            )
        },
        "products": [
            {k: p[k] for k in ("url", "sha256")}
            for p in report["products"]
            if p["used"]
        ],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    a = p.add_mutually_exclusive_group(required=True)
    a.add_argument("--event")
    a.add_argument("--dossier", type=Path)
    p.add_argument("--cache", type=Path, default=Path("kmt-cache"))
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--evidence", type=Path)
    p.add_argument("--control", action="store_true")
    p.add_argument("--without-binary", action="store_true")
    p.add_argument("--refresh", action="store_true")
    opt = p.parse_args()
    event = opt.event
    if opt.dossier:
        d = json.loads(opt.dossier.read_text())
        target = d.get("dossier", d).get("target", d)
        event = target.get("catalog_id") or target["id"]
    report = analyze(event, opt.cache, not opt.without_binary, opt.control, opt.refresh)
    for path, value in [(opt.output, report), (opt.evidence, compact_evidence(report))]:
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    print(
        report["event"],
        report["assessment"],
        report["measurements"],
        report["comparison"],
    )


if __name__ == "__main__":
    main()
