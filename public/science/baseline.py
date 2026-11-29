"""Bounded joint transit screening of disjoint or overlapping archival light curves.

search_history(parts, known=None, args=None) accepts prepared dictionaries containing
full BJD TDB `t`, normalized linear flux `y`, uncertainty `dy`, quality/known mask
`ok`, and `source`. Settings may be attributes or dictionary keys prefixed `history_`.
Inference is conditional on the searched grid, selected dip centers and quantified
budgets. All scores are triage statistics; no detection probability is implied.
"""

import math
from dataclasses import dataclass
from itertools import combinations, zip_longest

import numpy as np
from astropy.timeseries import BoxLeastSquares


def setting(args, name, default):
    name = "history_" + name
    return (
        args.get(name, default)
        if isinstance(args, dict)
        else getattr(args, name, default)
    )


@dataclass
class Config:
    min_period: float
    max_period: float
    durations: np.ndarray
    max_bins: int
    bin_minutes: float
    max_raw: int
    max_dips: int
    max_trials: int
    max_boxes: int
    short_windows: int
    short_grid: int
    aliases: int
    all_dates: bool

    @classmethod
    def read(cls, args):
        c = cls(
            float(setting(args, "min_period", 0.5)),
            float(setting(args, "max_period", 3650)),
            np.array(
                sorted(
                    {
                        float(x) / 24
                        for x in setting(args, "durations_hours", [2, 4, 8, 12])
                    }
                )
            ),
            int(setting(args, "max_bins", 160000)),
            float(setting(args, "bin_minutes", 10)),
            int(setting(args, "max_raw", 8000000)),
            int(setting(args, "max_dips", 40)),
            int(setting(args, "max_trials", 12000)),
            int(setting(args, "max_boxes", 2200000)),
            int(setting(args, "short_windows", 8)),
            int(setting(args, "short_grid", 4000)),
            int(setting(args, "aliases", 16)),
            bool(setting(args, "all_dates", True)),
        )
        if not (
            0.1 <= c.min_period < c.max_period
            and math.isfinite(c.max_period)
            and 1 <= len(c.durations) <= 12
            and np.all(np.isfinite(c.durations))
            and min(c.durations) > 0
            and min(c.durations) < c.min_period
            and max(c.durations) <= 3
            and 2 <= c.max_dips <= 100
            and 100 <= c.max_trials <= 100000
            and 10000 <= c.max_boxes <= 20000000
            and 100 <= c.max_bins <= 1000000
            and 0 < c.bin_minutes <= 120
            and 100 <= c.max_raw
            and 0 <= c.short_windows <= 40
            and 80 <= c.short_grid <= 30000
            and 1 <= c.aliases <= 100
        ):
            raise ValueError("Invalid history window, duration or compute budget.")
        return c


def known_masks(known):
    output = []
    for k in known or []:
        try:
            p = float(k["period_days"])
            d = float(k["duration_hours"]) / 24
            if k.get("epoch_bjd_tdb") is not None:
                e = float(k["epoch_bjd_tdb"])
            else:
                e = (
                    float(k["epoch"])
                    + {"btjd": 2457000.0, "bkjd": 2454833.0, "bjd_tdb": 0.0}[
                        str(k.get("time_format", "")).lower()
                    ]
                )
        except (ValueError, TypeError, KeyError):
            continue
        if 0 < d < p / 3 and 2e6 < e < 3e6 and np.isfinite(p):
            output.append((e, p, d))
    return output


def binned(parts, known, c):
    raw = sum(len(s["t"]) for s in parts)
    if raw > c.max_raw:
        raise ValueError(
            f"{raw} input rows exceed the explicit raw-row limit of {c.max_raw}."
        )
    masks = known_masks(known)
    groups = []
    hashes = set()
    masked = bad = duplicates = duplicate_rows = 0
    exclusions = []
    source_diagnostics = []
    for i, s in enumerate(parts):
        source = s.get("source") or {}
        h = (
            (source["sha256"], source.get("series_key"))
            if source.get("sha256")
            else None
        )
        if h and h in hashes:
            duplicates += 1
            duplicate_rows += len(s["t"])
            exclusions.append(
                {
                    "source_index": i,
                    "excluded": len(s["t"]),
                    "reason": "duplicate_product_digest",
                }
            )
            continue
        if h:
            hashes.add(h)
        t, y, dy = [np.asarray(s[k], dtype=float) for k in ("t", "y", "dy")]
        ok = np.asarray(s.get("ok", np.ones(len(t), bool)), dtype=bool).copy()
        if any(a.ndim != 1 or len(a) != len(t) for a in [t, y, dy, ok]):
            raise ValueError("Input vectors must be aligned and one dimensional.")
        ok &= np.isfinite(t) & np.isfinite(y) & np.isfinite(dy) & (dy > 0)
        bad += len(t) - int(ok.sum())
        before = int(ok.sum())
        for e, p, d in masks:
            ok &= np.abs((t - e + p / 2) % p - p / 2) > 0.75 * d
        masked += before - int(ok.sum())
        t, y, dy = t[ok], y[ok], dy[ok]
        keep_count = len(t)
        source_diagnostics.append(
            {
                "source_index": i,
                "input_rows": len(s["t"]),
                "raw_rows_modelled": keep_count,
            }
        )
        if keep_count < len(s["t"]):
            exclusions.append(
                {
                    "source_index": i,
                    "excluded": len(s["t"]) - keep_count,
                    "reason": "input invalid, masked or catalog-mask cadence",
                }
            )
        if not keep_count:
            continue
        if t.min() < 2e6 or t.max() > 3e6:
            raise ValueError(
                "Input times must be full BJD TDB. Convert BKJD/BTJD before calling."
            )
        order = np.argsort(t)
        t, y, dy = t[order], y[order], dy[order]
        # Split real sampling gaps before filtering or assigning source regimes.
        # A lone nightly measurement remains a sample; no remote observing
        # night is imputed between it and the next measurement. Subday gaps may
        # be split further for a high-cadence space-based cadence sequence.
        spacing = np.diff(t)
        positive = spacing[spacing > 0]
        gap = (
            min(0.25, max(1 / 24, 10 * np.median(positive))) if len(positive) else 0.25
        )
        breaks = np.flatnonzero(spacing > gap) + 1
        for block in np.split(np.arange(len(t)), breaks):
            groups.append((t[block], y[block], dy[block], i))
    span_sum = sum(x[0][-1] - x[0][0] for x in groups)
    width = max(c.bin_minutes / 1440, span_sum / max(1, c.max_bins - len(groups) * 2))
    out = []
    for t, y, dy, i in groups:
        bins = np.floor((t - t[0]) / width).astype(np.int64)
        indices = np.r_[0, np.flatnonzero(np.diff(bins)) + 1]
        w = 1 / (dy * 1e6) ** 2
        sums = np.add.reduceat(w, indices)
        bt = np.add.reduceat((t - t[0]) * w, indices) / sums + t[0]
        by = np.add.reduceat((y - 1) * 1e6 * w, indices) / sums
        counts = np.diff(np.r_[indices, len(t)])
        out.append((bt, by, 1 / np.sqrt(sums), i, counts))
    nb = sum(len(x[0]) for x in out)
    if nb > c.max_bins:
        raise ValueError(
            "Binned input exceeded the explicit budget. Increase history_bin_minutes."
        )
    stats = {
        "raw_cadences": raw,
        "raw_rows_modelled": raw - masked - bad - duplicate_rows,
        "raw_rows_dropped_for_sparsity": 0,
        "raw_rows_in_runs_under_three": sum(len(g[0]) for g in groups if len(g[0]) < 3),
        "raw_rows_in_runs_under_ten": sum(len(g[0]) for g in groups if len(g[0]) < 10),
        "duplicate_rows_skipped": duplicate_rows,
        "modelled_input_by_source": source_diagnostics,
        "excluded_records": exclusions,
        "unmodelled_eligible_dates": False,
        "bin_time_approximation": "Each occupied bin's inverse-variance time and flux represent its recorded raw samples.",
        "usable_bins": nb,
        "effective_bin_minutes": float(width * 1440),
        "masked_known_additional": masked,
        "input_masked_or_invalid": bad,
        "maskable_known_ephemerides": len(masks),
        "duplicate_products_skipped": duplicates,
        "usable_sources": len({x[3] for x in out}),
        "continuous_sampling_runs": len(out),
    }
    return sorted(out, key=lambda x: x[0][0]), stats


class Samples:
    def __init__(self, groups, durations):
        self.groups = groups
        self.origin = float(min(x[0][0] for x in groups))
        t = np.concatenate([g[0] - self.origin for g in groups])
        order = np.argsort(t)
        self.t = t[order]
        y = np.concatenate([g[1] for g in groups])[order]
        dy = np.concatenate([g[2] for g in groups])[order]
        w = 1 / dy**2
        self.raw_count = np.r_[
            0, np.cumsum(np.concatenate([g[4] for g in groups])[order])
        ]
        self.weight = np.r_[0, np.cumsum(w)]
        self.flux = np.r_[0, np.cumsum(y * w)]
        self.span = float(self.t[-1] - self.t[0])
        # Pad sampling regions to include any predicted box intersecting even
        # one measurement. Merge nearby regions for computation, never treating
        # their span as exposure. Prefix sums count only actual observed dates.
        self.windows = []
        margin = float(max(durations)) / 2
        deltas = np.diff(self.t)
        self.dense_span = float(np.sum(deltas[deltas <= 0.25]))
        chunks = np.split(self.t, np.flatnonzero(deltas > max(3.0, 2 * margin)) + 1)
        for dates in chunks:
            self.windows.append((float(dates[0] - margin), float(dates[-1] + margin)))
        self.compute_span = sum(hi - lo for lo, hi in self.windows)
        self.floors = {}
        sample = self.t[
            np.linspace(0, len(self.t) - 1, min(3500, len(self.t)), dtype=int)
        ]
        for d in durations:
            val, formal, valid = self.measure(sample, d)
            ratios = val[valid] / formal[valid]
            # Inflation factor from off-event trial centers, robust to isolated dips.
            scatter = (
                1.4826 * np.median(np.abs(ratios - np.median(ratios)))
                if len(ratios) > 15
                else 1.0
            )
            self.floors[float(d)] = max(1.0, float(scatter))

    def measure(self, center, d):
        # In-box halves must both have data. Both sidebands are required. Mean
        # levels come from prefix sums; years without observations consume no bins.
        a, b, c, m, e, f, g = (
            np.searchsorted(self.t, center + d * r)
            for r in (-1.8, -0.8, -0.5, 0, 0.5, 0.8, 1.8)
        )

        def level(l, r):
            w = self.weight[r] - self.weight[l]
            v = self.flux[r] - self.flux[l]
            return v / np.maximum(w, 1.0e-30), 1 / np.maximum(w, 1.0e-30)

        left, vl = level(a, b)
        rin, vi = level(c, e)
        right, vr = level(f, g)
        depth = (left + right) / 2 - rin
        sigma = np.sqrt(vi + (vl + vr) / 4)
        good = (
            (b - a >= 2)
            & (g - f >= 2)
            & (m - c >= 1)
            & (e - m >= 1)
            & np.isfinite(depth)
            & np.isfinite(sigma)
        )
        return depth, sigma, good

    def dips(self, c):
        proposals = []
        for d in c.durations:
            v, s, ok = self.measure(self.t, d)
            z = np.where(ok, v / s / self.floors[float(d)], -np.inf)
            # Local maxima in time are clustered explicitly after candidate pooling.
            # scipy maximum_filter is index-based and would bridge long cadence gaps.
            peaks = np.flatnonzero(
                (z >= np.r_[-np.inf, z[:-1]]) & (z > np.r_[z[1:], -np.inf]) & (z >= 2.5)
            )
            if len(peaks) > c.max_dips * 20:
                peaks = peaks[
                    np.argpartition(z[peaks], -c.max_dips * 20)[-c.max_dips * 20 :]
                ]
            proposals.extend(
                (float(z[i]), float(self.t[i]), float(d), float(v[i])) for i in peaks
            )
        kept = []
        for item in sorted(proposals, reverse=True):
            if all(abs(item[1] - prior[1]) > max(item[2], prior[2]) for prior in kept):
                kept.append(item)
            if len(kept) >= c.max_dips:
                break
        return kept

    def scores(self, periods, epochs, durations):
        n = len(periods)
        event_parts = []
        win = np.zeros(n)
        fin = np.zeros(n)
        nboxes = 0
        in_raw = np.zeros(n, dtype=int)
        in_bins = np.zeros(n, dtype=int)
        events = np.zeros(n, dtype=int)
        resolved = np.zeros(n, dtype=int)
        positive = np.zeros(n, dtype=int)
        strong = np.zeros(n, dtype=int)
        left_half = np.zeros(n)
        right_half = np.zeros(n)
        factors = np.array([self.floors.get(float(d), 1.0) for d in durations])
        totalw = self.weight[-1]
        totalf = self.flux[-1]
        for lo, hi in self.windows:
            start = np.ceil((lo - epochs) / periods).astype(int)
            end = np.floor((hi - epochs) / periods).astype(int)
            count = np.maximum(0, end - start + 1)
            total = int(count.sum())
            nboxes += total
            if not total:
                continue
            ids = np.repeat(np.arange(n), count)
            cycles = (
                np.repeat(start, count)
                + np.arange(total)
                - np.repeat(np.cumsum(count) - count, count)
            )
            centers = epochs[ids] + cycles * periods[ids]
            half = durations[ids] / 2
            a = np.searchsorted(self.t, centers - half)
            b = np.searchsorted(self.t, centers + half, side="left")
            nonempty = b > a
            ids, centers, a, b = (
                ids[nonempty],
                centers[nonempty],
                a[nonempty],
                b[nonempty],
            )
            if not len(ids):
                continue
            # A sparse sample need not have observations on both neighbouring
            # nights. It enters the joint box model with its measured weight.
            w = self.weight[b] - self.weight[a]
            f = self.flux[b] - self.flux[a]
            mid = np.searchsorted(self.t, centers)
            win += np.bincount(ids, weights=w, minlength=n)
            fin += np.bincount(ids, weights=f, minlength=n)
            events += np.bincount(ids, minlength=n)
            resolved += np.bincount(
                ids, weights=(b - a >= 3) & (a < mid) & (mid < b), minlength=n
            ).astype(int)
            in_bins += np.bincount(ids, weights=b - a, minlength=n).astype(int)
            in_raw += np.bincount(
                ids, weights=self.raw_count[b] - self.raw_count[a], minlength=n
            ).astype(int)
            event_parts.append((ids, centers, w, f))
        wout = totalw - win
        valid = (win > 0) & (wout > 1.0e-12 * max(totalw, 1.0e-30))
        eps = 1.0e-30
        outmean = (totalf - fin) / np.maximum(wout, eps)
        depth = outmean - fin / np.maximum(win, eps)
        unc = factors * np.sqrt(1 / np.maximum(win, eps) + 1 / np.maximum(wout, eps))
        snr = np.where(valid, depth / unc, 0.0)
        for ids, centers, w, f in event_parts:
            de = outmean[ids] - f / np.maximum(w, eps)
            se = factors[ids] * np.sqrt(
                1 / np.maximum(w, eps) + 1 / np.maximum(wout[ids], eps)
            )
            positive += np.bincount(ids, weights=de > 0, minlength=n).astype(int)
            strong += np.bincount(ids, weights=de > 2 * se, minlength=n).astype(int)
            left_half += np.bincount(
                ids, weights=(centers < self.span / 2) * w * de, minlength=n
            )
            right_half += np.bincount(
                ids, weights=(centers >= self.span / 2) * w * de, minlength=n
            )
        events[~valid] = 0
        depth[~valid] = 0.0
        return (
            depth,
            unc,
            snr,
            events,
            positive,
            strong,
            left_half,
            right_half,
            nboxes,
            resolved,
            in_bins,
            in_raw,
        )


def sparse_seeds(dips, span, c, limit):
    low = max(c.min_period, 15.0)
    high = min(span, c.max_period)
    pairs = []
    if high < low:
        return [], {"eligible_pairs": 0, "possible_integer_cycle_counts": 0}
    possible = 0
    for a, b in combinations(dips, 2):
        diff = abs(a[1] - b[1])
        first = max(1, math.ceil(diff / high))
        last = math.floor(diff / low)
        if last < first:
            continue
        possible += last - first + 1
        pairs.append((min(a[0], b[0]), a, b, first, last))
    pairs.sort(key=lambda p: p[0], reverse=True)
    streams = []
    for rank, (_, a, b, first, last) in enumerate(pairs):
        # Strong pairs get a denser integer-cycle scan. If the number of
        # alternatives is large, sample across its full range and report the cap.
        take = min(
            last - first + 1, max(4, limit // max(1, min(len(pairs), 12 + rank * 2)))
        )
        cycles = np.unique(np.rint(np.linspace(first, last, take)).astype(int))
        t0 = min(a[1], b[1])
        diff = abs(a[1] - b[1])
        d = a[2] if a[0] >= b[0] else b[2]
        streams.append([(diff / k, t0, d, "paired_dips") for k in cycles])
    out = []
    for batch in zip_longest(*streams) if streams else ():
        for item in batch:
            if item is not None:
                out.append(item)
            if len(out) >= limit:
                return out, {
                    "eligible_pairs": len(pairs),
                    "possible_integer_cycle_counts": possible,
                }
    return out, {
        "eligible_pairs": len(pairs),
        "possible_integer_cycle_counts": possible,
    }


def short_seeds(data, c, limit):
    upper = min(15.0, c.max_period, data.span * 0.8)
    lower = c.min_period
    if upper <= lower or not c.short_windows:
        return [], {"short_bls_windows": 0}
    ds = c.durations[c.durations < min(lower * 0.5, upper / 6)]
    if not len(ds):
        return [], {"short_bls_windows": 0}
    # Individual source segments may contain the downlink gap of one sector.
    groups = {}
    for g in data.groups:
        groups.setdefault(g[3], []).append(g)
    ids = [
        k
        for k, gs in groups.items()
        if gs[-1][0][-1] - gs[0][0][0] >= 2 * lower and sum(len(g[0]) for g in gs) >= 12
    ]
    selected = (
        [
            ids[i]
            for i in np.unique(
                np.linspace(0, len(ids) - 1, min(len(ids), c.short_windows), dtype=int)
            )
        ]
        if ids
        else []
    )
    if not selected:
        return [], {"short_bls_windows": 0}
    max_span = max(groups[k][-1][0][-1] - groups[k][0][0][0] for k in selected)
    n = min(
        c.short_grid,
        max(100, int(np.ceil(1 + np.log(upper / lower) * max_span * 2 / min(ds)))),
    )
    grid = np.geomspace(lower, upper, n)
    step = np.log(upper / lower) / (n - 1)
    all_z = []
    fitted = []
    spans = []
    for k in selected:
        gs = groups[k]
        t, y, dy = (np.concatenate([g[j] for g in gs]) for j in (0, 1, 2))
        t -= data.origin
        order = np.argsort(t)
        t, y, dy = t[order], y[order], dy[order]
        model = BoxLeastSquares(t, y, dy)
        r = model.power(grid, ds, objective="likelihood", method="fast", oversample=5)
        power = np.nan_to_num(r.power, nan=0, posinf=0, neginf=0)
        center = np.median(power)
        scale = max(1.0, 1.4826 * np.median(np.abs(power - center)))
        all_z.append((power - center) / scale)
        fitted.append(r)
        spans.append(t[-1] - t[0])
    z = np.array(all_z)
    pool = z.sum(axis=0) / np.sqrt(len(z))
    indices = []

    def insert(scores, howmany):
        accepted = 0
        for i in np.argsort(-scores):
            if any(
                abs(math.log(grid[i] / grid[j])) < max(2 * step, min(ds) / max_span)
                for j in indices
            ):
                continue
            indices.append(int(i))
            accepted += 1
            if accepted == howmany:
                break

    insert(pool, 8)
    for row in z:
        insert(row, 2)
    streams = []
    for i in indices:
        k = int(np.argmax(z[:, i]))
        r = fitted[k]
        p = grid[i]
        d = float(ds[np.argmin(abs(ds - r.duration[i]))])
        e = float(r.transit_time[i])
        width = max(2 * step, 0.65 * d / spans[k])
        needed = max(3, math.ceil(4 * width * data.span / d))
        density = max(3, min(needed, limit // max(1, len(indices) * 3)))
        offsets = np.linspace(-width, width, density)
        offsets = sorted({0.0, *offsets}, key=abs)
        streams.append(
            [
                (p * math.exp(f), e + phase * d, d, "short_bls_pool")
                for f in offsets
                for phase in (0.0, -0.22, 0.22)
                if lower <= p * math.exp(f) <= upper
            ]
        )
    proposals = []
    for batch in zip_longest(*streams):
        proposals.extend(x for x in batch if x is not None)
        if len(proposals) >= limit:
            break
    return proposals[:limit], {
        "short_bls_windows": len(selected),
        "short_bls_seed_grid": [float(lower), float(upper), n],
        "short_bls_grid_trials_total": n * len(selected),
        "pooled_periodogram": True,
        "distinct_seed_families": len(indices),
    }


def evaluate(data, proposals, budget):
    scored = []
    used = trials = 0
    # Per-hypothesis worst-case event count never exceeds exposure/P + two
    # rounding terms per observing window. Bound actual allocations per batch.
    batch = []
    estimate = 0

    def finish(items):
        if not items:
            return 0
        p, e, d, lanes = zip(*items)
        p, e, d = map(np.asarray, (p, e, d))
        depth, err, snr, n, positive, strong, l, r, boxes, resolved, in_bins, in_raw = (
            data.scores(p, e, d)
        )
        for i, score in enumerate(snr):
            if n[i] < 2 or depth[i] <= 0:
                continue
            scored.append(
                {
                    "period_days": float(p[i]),
                    "epoch_bjd_tdb": float(e[i] + data.origin),
                    "duration_hours": float(d[i] * 24),
                    "depth_ppm": float(depth[i]),
                    "depth_error_ppm": float(err[i]),
                    "score": float(score),
                    "sampled_events": int(n[i]),
                    "well_sampled_events": int(resolved[i]),
                    "partially_sampled_events": int(n[i] - resolved[i]),
                    "in_transit_occupied_bins": int(in_bins[i]),
                    "in_transit_raw_rows": int(in_raw[i]),
                    "out_of_transit_raw_rows": int(data.raw_count[-1] - in_raw[i]),
                    "dimming_events": int(positive[i]),
                    "events_over_two_noise_scales": int(strong[i]),
                    "positive_in_both_time_halves": bool(l[i] > 0 and r[i] > 0),
                    "lane": lanes[i],
                }
            )
        return boxes

    for entry in proposals:
        predicted = math.ceil(data.compute_span / entry[0]) + len(data.windows) * 2
        if used + estimate + predicted > budget:
            used += finish(batch)
            batch = []
            estimate = 0
            if used + predicted > budget:
                continue
        if estimate + predicted > 30000 or len(batch) >= 256:
            used += finish(batch)
            batch = []
            estimate = 0
        batch.append(entry)
        estimate += predicted
        trials += 1
    used += finish(batch)
    return scored, trials, used


def ranking(fits, span, c):
    picks = []
    for item in sorted(fits, key=lambda r: r["score"], reverse=True):
        p, e, d = (
            item["period_days"],
            item["epoch_bjd_tdb"],
            item["duration_hours"] / 24,
        )
        # Collapse numerical refinements of the same clock; retain true integer
        # harmonics and distinct phases as competing aliases.
        similar = False
        for old in picks:
            pp = old["period_days"]
            phase = abs((e - old["epoch_bjd_tdb"] + pp / 2) % pp - pp / 2)
            if abs(p / pp - 1) * span < 0.6 * d and phase < 0.6 * d:
                similar = True
                break
        if similar:
            continue
        picks.append(item)
        if len(picks) == c.aliases + 1:
            break
    return picks


def scan(groups, c):
    data = Samples(groups, c.durations)
    dips = data.dips(c)
    short, short_stats = short_seeds(data, c, c.max_trials // 2)
    sparse, pair_stats = sparse_seeds(dips, data.span, c, c.max_trials - len(short))
    matches = []
    counts = {}
    spent = {}
    remaining = c.max_boxes
    for lane, ps, budget in [
        ("short_period", short, c.max_boxes // 2 if sparse else c.max_boxes),
        ("sparse_long_period", sparse, c.max_boxes),
    ]:
        fits, n, boxes = evaluate(data, ps, min(budget, remaining))
        matches.extend(fits)
        counts[lane] = n
        spent[lane] = boxes
        remaining -= boxes
    picks = ranking(matches, data.span, c)
    # A fit may be ranked purely by a single very deep event plus other quiet
    # epochs. Explicitly report evidence from repeat events, and retain singles.
    strong = [
        r
        for r in picks
        if r["sampled_events"] >= 2
        and r["dimming_events"] >= 2
        and r["score"] >= 6
        and (
            r["events_over_two_noise_scales"] >= 2
            or r["sampled_events"] >= 5
            and r["positive_in_both_time_halves"]
        )
    ]
    best = strong[0] if strong else (picks[0] if picks else None)
    aliases = [r for r in picks if r is not best][: c.aliases]
    competitive = sum(r["score"] >= best["score"] - 1 for r in aliases) if best else 0
    return {
        "best": best,
        "aliases": aliases,
        "passes_training_screen": bool(strong),
        "competitive_aliases_reported": competitive,
        "single_event_leads": [
            {
                "epoch_bjd_tdb": float(e + data.origin),
                "duration_hours": float(d * 24),
                "depth_ppm": float(dep),
                "single_window_score": float(z),
                "classification": "localized_dip_only",
            }
            for z, e, d, dep in dips[:12]
        ],
        "diagnostics": {
            "baseline_days": data.span,
            "subday_sampling_span_days": data.dense_span,
            "scheduling_interval_sum_days": data.compute_span,
            "integration_exposure_days": None,
            "exposure_note": "Intervals span timestamps only; actual exposure lengths were not supplied. Gaps contain no observations.",
            "raw_rows_in_coherent_model": int(data.raw_count[-1]),
            "coherent_model": "Weighted mean out of box minus mean in box over ALL occupied bins on the inputs' normalized flux scale. Local sidebands propose events and estimate noise inflation.",
            "sparse_period_range_days": [
                max(15.0, c.min_period),
                float(min(data.span, c.max_period)),
            ]
            if min(data.span, c.max_period) >= max(15.0, c.min_period)
            else None,
            "sparse_proposals": len(sparse),
            "short_proposals": len(short),
            "joint_trials_evaluated": counts,
            "predicted_boxes_evaluated": spent,
            "box_budget_per_scan": c.max_boxes,
            "period_hypothesis_budget_per_scan": c.max_trials,
            "box_budget_skipped_proposals": len(short)
            + len(sparse)
            - sum(counts.values()),
            "dip_seed_count": len(dips),
            "duration_noise_inflation": {
                str(round(d * 24, 5)): v for d, v in data.floors.items()
            },
            **short_stats,
            **pair_stats,
        },
    }


def validation(groups, best, c):
    if not best:
        return {"status": "no_training_ephemeris", "independent": True}
    d = best["duration_hours"] / 24
    data = Samples(groups, np.array([d]))
    p = best["period_days"]
    e = best["epoch_bjd_tdb"] - data.origin
    # Negative-control phases are measured without changing the preselected
    # primary ephemeris. Closely overlapping trial boxes are excluded.
    phases = np.array(
        [0.0, *[i / 32 for i in range(1, 32) if min(i, 32 - i) / 32 * p > 3 * d]]
    )
    per_phase_limit = math.ceil(data.compute_span / p) + 2 * len(data.windows)
    room = c.max_boxes // max(1, per_phase_limit)
    if room < 1:
        return {
            "status": "holdout_budget_exceeded",
            "independent": True,
            "sampled_events": 0,
        }
    if len(phases) > room:
        phases = phases[np.linspace(0, len(phases) - 1, room, dtype=int)]
    (
        dep,
        err,
        _z,
        n,
        positive,
        _strong,
        _left,
        _right,
        boxes,
        resolved,
        in_bins,
        in_raw,
    ) = data.scores(np.full(len(phases), p), e + phases * p, np.full(len(phases), d))
    comparable = (n[1:] > 0) & (n[1:] >= max(1, n[0] - 1))
    controls = dep[1:][comparable]
    control_noise = (
        1.4826 * np.median(np.abs(controls - np.median(controls)))
        if len(controls) >= 6
        else None
    )
    if not n[0]:
        status = "no_sampled_predicted_event"
        score = None
    else:
        score = float(dep[0] / max(err[0], control_noise or 0.0))
        if (
            score >= 4
            and positive[0] >= min(2, n[0])
            and len(controls) >= 6
            and np.sum(controls >= dep[0]) <= 1
        ):
            if resolved[0] < min(2, n[0]):
                status = "sparse_timing_support_only"
            else:
                status = "one_event_aligned" if n[0] == 1 else "timing_supported"
        else:
            status = (
                "timing_not_recovered"
                if len(controls) >= 6
                else "insufficient_reference_phases"
            )
    return {
        "status": status,
        "independent": True,
        "period_days": p,
        "epoch_bjd_tdb": best["epoch_bjd_tdb"],
        "duration_hours": d * 24,
        "depth_ppm": float(dep[0]) if n[0] else None,
        "depth_error_ppm": float(err[0]) if n[0] else None,
        "depth_over_noise": score,
        "held_out_to_training_depth_ratio": float(dep[0] / best["depth_ppm"])
        if n[0] and best["depth_ppm"] > 0
        else None,
        "predicted_boxes_evaluated": int(boxes),
        "sampled_events": int(n[0]),
        "well_sampled_events": int(resolved[0]),
        "partially_sampled_events": int(n[0] - resolved[0]),
        "in_transit_raw_rows": int(in_raw[0]),
        "out_of_transit_raw_rows": int(data.raw_count[-1] - in_raw[0]),
        "in_transit_occupied_bins": int(in_bins[0]),
        "dimming_events": int(positive[0]),
        "control_phases": len(controls),
        "control_phase_mad_ppm": float(control_noise)
        if control_noise is not None
        else None,
        "deeper_control_phases": int(np.sum(controls >= dep[0])) if n[0] else None,
        "positions_or_host_verified": False,
    }


def partitions(groups):
    # Each physical source stays entirely on one side. Overlap chains are
    # indivisible, including sources from different instruments or missions.
    ranges = {}
    for t, _, _, i in groups:
        a, b = ranges.get(i, (float("inf"), -float("inf")))
        ranges[i] = (min(a, t[0]), max(b, t[-1]))
    components = []
    for i, (a, b) in sorted(ranges.items(), key=lambda x: x[1][0]):
        if components and a <= components[-1][1]:
            components[-1][1] = max(b, components[-1][1])
            components[-1][2].add(i)
        else:
            components.append([a, b, {i}])
    if len(components) < 2:
        return groups, []
    # With several separated seasons withhold the entire most recent season;
    # otherwise withhold the final fully disjoint observing component.
    gaps = [
        i
        for i in range(1, len(components))
        if components[i][0] - components[i - 1][1] > 45
    ]
    k = gaps[-1] if len(gaps) >= 1 else len(components) - 1
    test_ids = set.union(*(v[2] for v in components[k:]))
    return [g for g in groups if g[3] not in test_ids], [
        g for g in groups if g[3] in test_ids
    ]


def search_history(parts, known=None, args=None):
    """Return a trained ephemeris, its aliases, locked holdout and all-date leads.

    `best` is selected using training samples only. `exploratory_all_dates` may
    also find hypotheses requiring two dated events across the split and can
    never be reported as an independent validation of itself. Finite/capped
    search limits are disclosed beside each fit; ordinary no-hypothesis results
    contain `best=None`. A single dimming yields no inferred orbital period.
    """
    c = Config.read(args)
    groups, input_stats = binned(parts, known, c)
    empty = {
        "schema": "transit-atlas/history-search/1",
        "best": None,
        "aliases": [],
        "independent_validation": {"status": "unavailable", "independent": False},
        "exploratory_all_dates": None,
        "single_event_leads": [],
        "diagnostics": input_stats,
        "triage_status": "insufficient_data",
    }
    if not groups:
        return empty
    # The split uses product availability only. A blank/corrupted held-out flux
    # array must not cause a different training period or a substitute holdout.
    anchors = []
    seen = set()
    for i, part in enumerate(parts):
        source = part.get("source") or {}
        h = (
            (source["sha256"], source.get("series_key"))
            if source.get("sha256")
            else None
        )
        if h and h in seen:
            continue
        if h:
            seen.add(h)
        times = np.asarray(part["t"])
        valid = times[np.isfinite(times) & (times > 2e6) & (times < 3e6)]
        if len(valid):
            anchors.append((np.array([valid.min(), valid.max()]), None, None, i))
    train_avail, test_avail = partitions(anchors)
    train_ids = sorted(a[3] for a in train_avail)
    test_ids = {a[3] for a in test_avail}
    held = [g for g in groups if g[3] in test_ids]
    if test_ids:
        # Fit training bins independently: changes in held-out flux/missingness
        # cannot affect their resolution when the finite-bin cap is reached.
        train_groups, train_stats = binned([parts[i] for i in train_ids], known, c)
        training = [(*g[:3], train_ids[g[3]], g[4]) for g in train_groups]
        input_stats["training_effective_bin_minutes"] = train_stats[
            "effective_bin_minutes"
        ]
    else:
        training = groups
    result = (
        scan(training, c)
        if training
        else {
            "best": None,
            "aliases": [],
            "single_event_leads": [],
            "passes_training_screen": False,
            "competitive_aliases_reported": 0,
            "diagnostics": {
                "reason": "No usable samples in the planned training windows."
            },
        }
    )
    best = result["best"]
    input_stats.update(
        training_source_indices=sorted({g[3] for g in training}),
        holdout_source_indices=sorted(test_ids),
        holdout_usable_source_indices=sorted({g[3] for g in held}),
        training_time_bjd_tdb=[
            float(min(g[0][0] for g in training)),
            float(max(g[0][-1] for g in training)),
        ]
        if training
        else None,
        holdout_time_bjd_tdb=[
            float(min(g[0][0] for g in held)),
            float(max(g[0][-1] for g in held)),
        ]
        if held
        else None,
        training_search=result["diagnostics"],
    )
    hold = (
        validation(held, best, c)
        if held
        else (
            {
                "status": "no_usable_holdout_samples",
                "independent": True,
                "sampled_events": 0,
            }
            if test_ids
            else empty["independent_validation"]
        )
    )
    explore = None
    if c.all_dates:
        whole = scan(groups, c) if test_ids else result
        explore = {
            "assessment": "exploratory_all_dates_including_any_holdout",
            "best": whole["best"],
            "aliases": whole["aliases"],
            "single_event_leads": whole["single_event_leads"],
            "passes_screen": whole["passes_training_screen"],
            "diagnostics": whole["diagnostics"],
        }

    def tested(scan_result):
        return (
            sum(
                scan_result.get("diagnostics", {})
                .get("joint_trials_evaluated", {})
                .values()
            )
            > 0
        )

    if c.all_dates and tested(whole):
        actually_evaluated = input_stats["raw_rows_modelled"]
    else:
        actually_evaluated = (
            sum(int(g[4].sum()) for g in training) if tested(result) else 0
        )
        if hold.get("predicted_boxes_evaluated", 0) > 0:
            actually_evaluated += sum(int(g[4].sum()) for g in held)
    input_stats["raw_rows_in_any_evaluated_clock"] = actually_evaluated
    input_stats["raw_rows_without_evaluated_clock"] = (
        input_stats["raw_rows_modelled"] - actually_evaluated
    )
    input_stats["unmodelled_eligible_dates"] = (
        actually_evaluated < input_stats["raw_rows_modelled"]
    )
    status = "no_repeat_passing_training_screen"
    if result["passes_training_screen"]:
        status = hold["status"] if test_ids else "unvalidated_training_peak"
    if result["passes_training_screen"] and result["competitive_aliases_reported"] > 0:
        status += "; period aliases remain"
    return {
        **empty,
        "best": best,
        "aliases": result["aliases"],
        "single_event_leads": result["single_event_leads"],
        "passes_training_screen": result["passes_training_screen"],
        "competitive_aliases_reported": result["competitive_aliases_reported"],
        "independent_validation": hold,
        "exploratory_all_dates": explore,
        "triage_status": status,
        "interpretation": "A bounded, hypothesis-seeded search. Period aliases, blended/eclipsing sources, correlated noise and calibration systematics require further investigation. Rank, depth errors and control-phase tests provide no calibrated false-alarm probability.",
    }
