"""Bounded multi-period and sparse-dimming screens for native ground photometry."""

import math

import numpy as np
from astropy.timeseries import BoxLeastSquares

DURATIONS = np.array([0.04, 0.08, 0.16, 0.24])
REFINED_DURATIONS = np.arange(2, 13) * 0.02
MAX_PEAKS = 6


def night_trend(t, flux):
    """Leave the entire observing date out of its slow baseline estimate."""
    dates, first, lengths = np.unique(
        np.floor(t), return_index=True, return_counts=True
    )
    med = np.array([np.median(flux[i : i + k]) for i, k in zip(first, lengths)])
    base = np.ones(len(dates))
    for i, date in enumerate(dates):
        left, right = dates.searchsorted([date - 10, date + 10], side="left")
        neighbours = np.r_[med[left:i], med[i + 1 : right]]
        if i - left >= 2 and right - i - 1 >= 2:
            base[i] = np.median(neighbours)
    return np.repeat(np.where(base > 0, base, 1), lengths)


def remove_slow_trend(t, flux, err, train):
    # Select preprocessing strictly by training scatter. For the held window
    # only use its own neighbours; the recipe never depends on transit phase.
    baseline = night_trend(t[train], flux[train])
    original = np.median(abs(flux[train] - np.median(flux[train])))
    clean = flux[train] / baseline
    revised = np.median(abs(clean - np.median(clean)))
    if original <= 0 or revised >= 0.85 * original:
        return flux, err, "training median"
    whole = np.ones(len(t))
    whole[train] = baseline
    whole[~train] = night_trend(t[~train], flux[~train])
    return (
        flux / whole,
        err / whole,
        "leave-date-out median within 10 days; at least two neighbouring dates on either side",
    )


def phase_mask(t, p, e, d):
    return abs((t - e + p / 2) % p - p / 2) <= d / 2


def event_tests(t, flux, err, period, epoch, duration):
    """Measure individual dips relative to nearby samples in the same cycle."""
    cycles = np.rint((t - epoch) / period).astype(np.int64)
    observed = np.unique(cycles[abs(t - (epoch + period * cycles)) <= duration / 2])
    outer = min(4 * duration, period * 0.45)
    depths, noises, parity = [], [], []
    for cycle in observed:
        mid = epoch + period * cycle
        left, inner_left, start = t.searchsorted(
            mid + np.array([-outer, -duration, -duration / 2])
        )
        finish, inner_right, right = t.searchsorted(
            mid + np.array([duration / 2, duration, outer]), side="right"
        )
        if finish - start < 2 or inner_left - left + right - inner_right < 3:
            continue
        baseline = np.r_[flux[left:inner_left], flux[inner_right:right]]
        level = np.median(baseline)
        scatter = 1.4826 * np.median(abs(baseline - level))
        noises.append(max(float(np.median(err[start:finish])), float(scatter), 1e-9))
        depths.append(level - np.median(flux[start:finish]))
        parity.append(cycle % 2)
    z = np.divide(depths, noises) if depths else np.array([])
    values = np.asarray(depths)
    odd = np.asarray(parity, dtype=bool)
    return {
        "sampled_events": len(z),
        "positive_events": int(np.sum(z > 0)),
        "median_depth_ppm": float(np.median(values) * 1e6) if len(z) else None,
        "event_score": float(np.sum(np.clip(z, -10, 10)) / max(1, np.sqrt(len(z)))),
        "odd_depth_ppm": float(np.median(values[odd]) * 1e6) if odd.any() else None,
        "even_depth_ppm": float(np.median(values[~odd]) * 1e6)
        if (~odd).any()
        else None,
    }


def daily_alias(period, span):
    return any(
        abs(period / (day * multiple) - 1) < min(0.008, 0.25 * day / span)
        for day in (1.0, 0.99726957)
        for multiple in (0.5, 1, 2, 3, 4, 5)
    )


def related_masks(a, b):
    """Same dimmings, including harmonics that predict merely a subset of events."""
    smaller = min(np.count_nonzero(a), np.count_nonzero(b))
    return smaller > 0 and np.count_nonzero(a & b) >= 0.70 * smaller


def trial_pass(t, y, sigma, train, periods, pass_name, noise, detection_baseline=None):
    origin = t[0]
    dt = t[train] - origin
    baseline = 1 if detection_baseline is None else detection_baseline
    model = BoxLeastSquares(
        dt,
        np.clip(y[train] / baseline, 1 - 12 * noise, 1 + 12 * noise),
        dy=sigma[train] / baseline,
    )
    raw = model.power(periods, DURATIONS, objective="likelihood", oversample=5)
    power = np.nan_to_num(raw.power, nan=-np.inf)
    maxima = np.flatnonzero(
        (power >= np.r_[-np.inf, power[:-1]]) & (power > np.r_[power[1:], -np.inf])
    )
    maxima = maxima[np.argsort(power[maxima])[::-1]]
    # Keep separate local maxima before oversampling their period neighbourhoods.
    selected, seed_masks = [], []
    for j in maxima[:160]:
        if any(abs(j - k) <= 3 for k in selected):
            continue
        coverage = phase_mask(dt, periods[j], raw.transit_time[j], raw.duration[j])
        if any(related_masks(coverage, m) for m in seed_masks):
            continue
        selected.append(j)
        seed_masks.append(coverage)
        if len(selected) == 12:
            break
    if not selected:
        return [], [], 0
    groups = [
        np.linspace(periods[max(0, j - 2)], periods[min(len(periods) - 1, j + 2)], 161)
        for j in selected
    ]
    grid = np.unique(np.concatenate(groups))
    fit = model.power(grid, REFINED_DURATIONS, objective="likelihood", oversample=16)
    winners = []
    for g in groups:
        ix = grid.searchsorted(g)
        winners.append(ix[np.nanargmax(fit.power[ix])])
    peaks, masks = [], []
    for i in sorted(set(winners), key=lambda i: fit.power[i], reverse=True):
        p, e, d = (
            float(fit.period[i]),
            float(origin + fit.transit_time[i]),
            float(fit.duration[i]),
        )
        mask = phase_mask(t, p, e, d)
        if any(related_masks(mask[train], old[train]) for old in masks):
            continue
        alias = daily_alias(p, np.ptp(dt))
        train_ev = event_tests(t[train], y[train], sigma[train], p, e, d)
        hold = event_tests(t[~train], y[~train], sigma[~train], p, e, d)
        depth, snr = float(fit.depth[i]), float(fit.depth_snr[i])
        training_ok = (
            0 < depth <= 0.15
            and snr >= 8
            and train_ev["sampled_events"] >= 3
            and train_ev["event_score"] >= 4
        )
        passed = (
            training_ok
            and hold["sampled_events"] >= 2
            and hold["event_score"] >= 3.5
            and 2 * hold["positive_events"] > hold["sampled_events"]
        )
        peaks.append(
            {
                "period_days": p,
                "epoch_archive_day": e,
                "duration_hours": d * 24,
                "depth_ppm": depth * 1e6,
                "train_bls_depth_snr": snr,
                "near_solar_or_sidereal_alias": alias,
                "train_events": train_ev,
                "locked_holdout": hold,
                "passes_training_screen": bool(training_ok),
                "passes_locked_screen": bool(passed and not alias),
                "alias_followup": bool(
                    alias
                    and passed
                    and snr >= 12
                    and hold["sampled_events"] >= 3
                    and hold["event_score"] >= 5
                ),
                "search_pass": pass_name,
            }
        )
        masks.append(mask)
        if len(peaks) == MAX_PEAKS:
            break
    return peaks, masks, len(grid)


def periodic_search(t, f, sigma, train, noise):
    span = np.ptp(t[train])
    high = min(180.0, span / 2)
    periods = np.geomspace(
        0.5, high, int(np.clip(np.ceil(span * np.log(high / 0.5) / 0.08), 1024, 16000))
    )
    first, masks, n_grid = trial_pass(t, f, sigma, train, periods, "original", noise)
    if not first:
        raise ValueError("BLS returned no finite training peak")
    peaks = list(first)
    anchor = next(
        ((p, m) for p, m in zip(first, masks) if p["passes_training_screen"]), None
    )
    n_scan = 1
    additional = []
    if anchor:
        # Omit the primary's predicted windows, without subtracting a synthetic
        # box or using the holdout to select a residual model.
        best, _ = anchor
        keep = ~phase_mask(
            t,
            best["period_days"],
            best["epoch_archive_day"],
            2 * best["duration_hours"] / 24,
        )
        if keep[train].sum() >= 60 and keep[~train].sum() >= 20:
            residual, _, n = trial_pass(
                t[keep],
                f[keep],
                sigma[keep],
                train[keep],
                periods,
                "primary_windows_masked",
                noise,
            )
            additional.extend(residual)
            n_grid += n
            n_scan += 1

    # Offset differences between observing nights can suppress short dips in a
    # global periodogram. Use per-night medians ONLY for an additional training
    # fit. Select the branch using discovery scatter, then verify independently
    # on the undivided flux. The original pass retains full-night dimmings.
    _, ix, counts = np.unique(np.floor(t[train]), return_index=True, return_counts=True)
    training_flux = f[train]
    nightly = np.repeat(
        [
            np.median(training_flux[i : i + n]) if n >= 5 else 1.0
            for i, n in zip(ix, counts)
        ],
        counts,
    )
    nightly = np.where(nightly > 0, nightly, 1)
    nightly_flux = training_flux / nightly
    ratio = np.median(abs(nightly_flux - np.median(nightly_flux))) / max(
        1e-9, np.median(abs(training_flux - np.median(training_flux)))
    )
    if ratio < 0.95 and np.count_nonzero(nightly != 1) >= 0.5 * len(nightly):
        extras, _, n = trial_pass(
            t,
            f,
            sigma,
            train,
            periods,
            "nightly_zero_points",
            noise,
            detection_baseline=nightly,
        )
        additional.extend(extras)
        n_grid += n
        n_scan += 1
    # Resolve equivalent clocks using only discovery evidence, including
    # clocks that coincide with one of the aliases on the original grid.
    for cand in additional:
        alt = phase_mask(
            t,
            cand["period_days"],
            cand["epoch_archive_day"],
            cand["duration_hours"] / 24,
        )
        overlap = next(
            (j for j, m in enumerate(masks) if related_masks(m[train], alt[train])),
            None,
        )
        if overlap is None:
            peaks.append(cand)
            masks.append(alt)
        elif (
            cand["train_events"]["event_score"]
            > peaks[overlap]["train_events"]["event_score"]
        ):
            peaks[overlap] = cand
            masks[overlap] = alt
    # Independent candidates must keep their predictive power after masking
    # dimmings attributed to stronger clocks. Use only training diagnostics to
    # rank clocks and to define all exclusions, including solar-day aliases.
    keep = np.ones(len(t), dtype=bool)
    anchors = []
    ranking = sorted(
        peaks,
        key=lambda q: (q is (anchor[0] if anchor else None), q["train_bls_depth_snr"]),
        reverse=True,
    )
    for q in ranking:
        if not q["passes_training_screen"]:
            continue
        args = q["period_days"], q["epoch_archive_day"], q["duration_hours"] / 24
        usable_training = True
        if anchors:
            discovery = train & keep
            later = (~train) & keep
            a = event_tests(t[discovery], f[discovery], sigma[discovery], *args)
            b = event_tests(t[later], f[later], sigma[later], *args)
            q["other_clocks_excluded"] = {
                "periods_days": list(anchors),
                "train": a,
                "holdout": b,
            }
            usable_training = a["sampled_events"] >= 3 and a["event_score"] >= 4
            surviving = (
                usable_training
                and b["sampled_events"] >= 2
                and b["event_score"] >= 3.5
                and 2 * b["positive_events"] > b["sampled_events"]
            )
            q["passes_locked_screen"] &= surviving
            q["alias_followup"] &= surviving
        if usable_training and len(anchors) < 4:
            anchors.append(q["period_days"])
            keep &= ~phase_mask(t, args[0], args[1], 2 * args[2])
    accepted = [p for p in peaks if p["passes_locked_screen"]]
    return {
        "best_peak": accepted[0] if accepted else first[0],
        "tested_peaks": peaks,
        "period_range_days": [0.5, float(high)],
        "trial_periods": len(periods),
        "refinement_periods": n_grid,
        "search_passes": n_scan,
        "trial_durations_hours": (DURATIONS * 24).tolist(),
        "refined_durations_hours": (REFINED_DURATIONS * 24).tolist(),
        "nightly_normalized_training_scatter_ratio": float(ratio),
        "residual_anchor": anchor[0]["period_days"] if anchor else None,
    }


def sparse_search(t, flux, sigma, periodic=()):
    """Search for one or two locally bracketed dimmings without defining a period."""
    if len(t) < 9:
        return []
    # Search native, sorted, distinct times. Every selected dip needs separate
    # controls on BOTH sides and multiple in-dip samples below both controls.
    prefix = np.r_[0.0, np.cumsum(flux - 1)]
    events = []
    for d in DURATIONS:
        bounds = [
            t.searchsorted(t + s * d, side=side)
            for s, side in [
                (-2.5, "left"),
                (-0.65, "right"),
                (-0.5, "left"),
                (0.5, "right"),
                (0.65, "left"),
                (2.5, "right"),
            ]
        ]
        a, b, c, e, g, h = bounds
        n = e - c
        ok = (b - a >= 3) & (h - g >= 3) & (n >= 3)
        local = np.minimum(
            (prefix[b] - prefix[a]) / np.maximum(1, b - a),
            (prefix[h] - prefix[g]) / np.maximum(1, h - g),
        )
        depth = local - (prefix[e] - prefix[c]) / np.maximum(1, n)
        rough = np.where(ok, depth / sigma, -np.inf)
        candidates = np.flatnonzero(rough >= 2.5)
        covered = []
        for i in candidates[np.argsort(rough[candidates])[::-1]]:
            if any(abs(t[i] - m) < d for m in covered):
                continue
            covered.append(t[i])
            if len(covered) > 24:
                break
            before, inside, after = (
                flux[a[i] : b[i]],
                flux[c[i] : e[i]],
                flux[g[i] : h[i]],
            )
            left, right = np.median(before), np.median(after)
            scatter = max(
                float(np.median(sigma[a[i] : h[i]])),
                1.4826 * np.median(abs(before - left)),
                1.4826 * np.median(abs(after - right)),
                1e-9,
            )
            floor = min(left, right)
            dep = floor - np.median(inside)
            deep = np.flatnonzero(inside < floor - 2.5 * scatter)
            if (
                len(deep) < 3
                or len(deep) < 0.6 * len(inside)
                or abs(left - right) > max(2 * scatter, 0.5 * dep)
            ):
                continue
            dimt = t[c[i] : e[i]][deep]
            if dimt[-1] - dimt[0] < d / 5 or max(np.diff(dimt)) > 0.46 * d:
                continue
            score = dep / scatter * math.sqrt(min(len(deep), 4))
            if not (0 < dep <= 0.30 and score >= 8):
                continue
            mid = float((dimt[0] + dimt[-1]) / 2)
            if any(
                phase_mask(
                    mid,
                    p["period_days"],
                    p["epoch_archive_day"],
                    p["duration_hours"] / 24 + d,
                )
                for p in periodic
            ):
                continue
            events.append(
                {
                    "epoch_archive_day": mid,
                    "duration_hours": float(d * 24),
                    "depth_ppm": float(dep * 1e6),
                    "score": float(score),
                    "n_inside": len(deep),
                    "n_control_before": len(before),
                    "n_control_after": len(after),
                }
            )
    chosen = []
    for event in sorted(events, key=lambda e: -e["score"]):
        if all(
            abs(event["epoch_archive_day"] - e["epoch_archive_day"])
            > max(e["duration_hours"], event["duration_hours"]) / 24
            for e in chosen
        ):
            chosen.append(event)
    # Crowded trains of dips are not isolated single/double events.
    if len(chosen) > 2:
        return []
    return sorted(chosen, key=lambda e: e["epoch_archive_day"])
