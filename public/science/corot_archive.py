"""Read the original CoRoT N2-4.4 exoplanet-channel light curves from CDS.

python science/corot_archive.py --id 102890318 --cache corot-cache --output result.json
python science/discover.py --mission CoRoT
"""

import argparse
import csv
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
from astropy.io import fits
from astropy.timeseries import BoxLeastSquares

ROOT = "https://vizier.cfa.harvard.edu"
ASU = ROOT + "/viz-bin/asu-tsv"
BASE = ROOT + "/ftp/cats/B/corot/files/"
DOC = ROOT + "/ftp/cats/B/corot/COROT-N2_DATA_publication_web.pdf"
TABLE = "B/corot/Faint_star"
COLS = ["FileName", "CoRoT", "Run", "RAJ2000", "DEJ2000"]
FILE = re.compile(
    r"N2-4\.4/(\d{4})/(\d{2})/(\d{2})/EN2_STAR_(MON|CHR|IMAG)_(\d{10})_(\d{8}T\d{6})_(\d{8}T\d{6})\.fits"
)


def identifier(target):
    for text in (
        target.get("catalog_id"),
        target.get("id"),
        *(target.get("aliases") or []),
    ):
        m = re.fullmatch(r"corot[- ]0?(\d{9})", str(text or ""), re.IGNORECASE)
        if m:
            return int(m.group(1))
    return None


def separation(ra, dec, other_ra, other_dec):
    a, d, b, f = np.radians([ra, dec, other_ra, other_dec])
    h = np.sin((f - d) / 2) ** 2 + np.cos(d) * np.cos(f) * np.sin((b - a) / 2) ** 2
    return float(np.degrees(2 * np.arcsin(np.sqrt(np.clip(h, 0, 1)))) * 3600)


def lookup(target, radius=10):
    host = identifier(target)
    params = {"-source": TABLE, "-out": ",".join(COLS), "-out.max": "1000"}
    if host:
        params["CoRoT"] = str(host)
    else:
        a, d = float(target["ra"]), float(target["dec"])
        if not (0 <= a < 360 and -90 <= d <= 90):
            raise ValueError("Invalid sky coordinates")
        params.update({"-c": f"{a:.8f} {d:+.8f}", "-c.rs": str(radius)})
    url = ASU + "?" + urlencode(params)
    with urlopen(
        Request(url, headers={"Accept": "text/tab-separated-values"}), timeout=30
    ) as response:
        data = response.read(2_000_001)
    if len(data) > 2_000_000:
        raise ValueError("CoRoT response exceeds metadata limit")
    content = data.decode("utf-8-sig")
    lines = [l for l in content.splitlines() if l and not l.startswith("#")]
    info = content.lower()
    if "#error" in info or "<html" in info or "#fatal" in info:
        raise ValueError("CoRoT catalogue query failed")
    if not lines and ("#votable" in info or "#coosys" in info or "#resource" in info):
        return [], url, hashlib.sha256(data).hexdigest()
    if len(lines) < 3 or lines[0].split("\t") != COLS:
        raise ValueError("Unexpected CoRoT catalogue response")
    matches = []
    for row in csv.reader(lines[3:], delimiter="\t"):
        if len(row) != len(COLS):
            raise ValueError("Malformed CoRoT metadata")
        filename, star, run, a, d = [x.strip() for x in row]
        m = FILE.fullmatch(filename)
        if not m or int(m[5]) != int(star) or host and int(star) != host:
            raise ValueError("Conflicting native file/target identity")
        sep = (
            separation(float(target["ra"]), float(target["dec"]), float(a), float(d))
            if target.get("ra") is not None
            else 0
        )
        matches.append(
            {
                "url": BASE + filename,
                "access_url": BASE + filename,
                "filename": filename.rsplit("/", 1)[1],
                "ra": float(a),
                "dec": float(d),
                "native_run": run,
                "corot_id": int(star),
                "separation_arcsec": sep,
                "mission": "CoRoT",
                "source": "CDS CoRoT N2-4.4",
                "instrument": "CoRoT",
                "format": "corot",
                "band": "white",
                "pipeline": "N2-4.4",
                "kind": "photometry",
                "access_format": "application/fits",
                "obs_id": filename,
                "expected_target": f"CoRoT {int(star)}",
                "provenance_url": url,
                "association": "exact_identifier" if host else "position_cone",
            }
        )
    if len(matches) >= 1000 or "truncated" in info or "overflow" in info:
        raise ValueError("CoRoT lookup is incomplete")
    unique = {m["corot_id"] for m in matches}
    for m in matches:
        m["isolated_catalogue_match"] = len(unique) == 1 and m["separation_arcsec"] <= 1
    return matches, url, hashlib.sha256(data).hexdigest()


def gather_observations(target, cache=None):
    start = datetime.now(UTC).isoformat()
    # A negative exact-ID result differs from a failed lookup. Cheap footprint
    # rejection uses both full mission eyes with wide margins.
    if not identifier(target) and (
        not (-20 < float(target["dec"]) < 20)
        or not (85 < float(target["ra"]) < 115 or 265 < float(target["ra"]) < 300)
    ):
        return {
            "status": "complete",
            "observations": [],
            "sources": [
                {
                    "name": "CDS CoRoT N2-4.4",
                    "status": "complete",
                    "rows": 0,
                    "service_url": BASE,
                    "checked_at": start,
                    "detail": "Outside the bounding boxes of the archived faint-star fields.",
                }
            ],
        }
    rows, url, sha = lookup(target)
    return {
        "status": "complete",
        "observations": rows,
        "sources": [
            {
                "name": "CDS CoRoT N2-4.4",
                "status": "complete",
                "rows": len(rows),
                "queries": [url],
                "checked_at": start,
                "sha256": sha,
            }
        ],
        "scope": "Exact CoRoT catalogue identifier or a 10 arcsecond cone over the faint-star release.",
    }


def discover_products(target):
    report = gather_observations(target)
    report["products"] = report.pop("observations")
    return report


def read_product(path, product, target, diagnostics=None):
    if not str(product.get("access_url") or product.get("url") or "").startswith(BASE):
        raise ValueError("Expected an original CoRoT archive product")
    native = int(product["corot_id"])
    host = identifier(target)
    if host != native and (
        host is not None or not product.get("isolated_catalogue_match")
    ):
        raise ValueError("Ambiguous CoRoT source association")
    with fits.open(path, memmap=False) as hdus:
        h = hdus[0].header
        if (
            str(h.get("TELESCOP")).upper() != "COROT"
            or str(h.get("N2_VER")) != "4.4"
            or h.get("COROTID") != native
        ):
            raise ValueError(
                "FITS instrument, release or target does not match catalogue"
            )
        if h.get("RUN_CODE") != product.get("native_run"):
            raise ValueError("FITS run differs from catalogue")
        a, d = float(h["ALPHA"]), float(h["DELTA"])
        sep = separation(a, d, product["ra"], product["dec"])
        if sep > 1 or (
            target.get("ra") is not None
            and separation(a, d, target["ra"], target["dec"]) > 2
        ):
            raise ValueError("FITS coordinates contradict the assigned host")
        table = hdus["BAR"]
        names = set(table.columns.names)
        if not {"DATETT", "DATEBARTT", "STATUS", "WHITEFLUX"}.issubset(names):
            raise ValueError("Missing measured white-light BAR series")
        if (
            str(table.columns["DATEBARTT"].unit).upper().replace("_", " ")
            != "JULIAN DAY"
        ):
            raise ValueError("Unexpected CoRoT timestamp unit")
        t = np.array(table.data["DATEBARTT"], dtype=float)
        f = np.array(table.data["WHITEFLUX"], dtype=float)
        flags = np.array(table.data["STATUS"], dtype=int)
        valid = np.isfinite(t) & (t > 50000) & (t < 57000) & np.isfinite(f) & (f > 0)
        flags[~valid] = 1
        if not (flags == 0).any():
            raise ValueError("No unflagged native observations")
        if np.any(np.abs(t[flags == 0] - table.data["DATETT"][flags == 0]) > 0.02):
            raise ValueError("Implausible native barycentric timestamps")
        t += 2400000.0
        measured = sorted(
            names.intersection(
                {
                    "REDFLUX",
                    "GREENFLUX",
                    "BLUEFLUX",
                    "WHITEFLUX",
                    "WHITEFLUXDEV",
                    "REDFLUXDEV",
                    "GREENFLUXDEV",
                    "BLUEFLUXDEV",
                    "BG",
                    "CENX",
                    "CENY",
                }
            )
        )
        alternatives = [k.name for k in hdus if k.name in ("BARFILL", "SYSTEMATIC")]
        meta = {
            "header_target": f"CoRoT {native}",
            "header_separation_arcsec": sep,
            "type": "photometry",
            "instrument": "CoRoT",
            "band": "white",
            "flux_column": "WHITEFLUX",
            "native_run": h["RUN_CODE"],
            "time_conversion": "CoRoT N2-4.4 BAR DATEBARTT + 2400000.0; mission-defined reduced barycentric dynamical JD (data manual 1.3.1).",
            "quality_rule": "Original BAR rows with STATUS=0, finite positive WHITEFLUX and valid timestamp. Exclude interpolated and reprocessed alternatives.",
            "alternative_extensions": alternatives,
            "measured_channels": measured,
            "contamination_fraction": h.get("CONTFACT"),
            "attribution": "native identifier"
            if host == native
            else "unique position within 1 arcsec",
        }
        if isinstance(h.get("EXPTIME"), (int, float)) and 0 < h["EXPTIME"] <= 512:
            meta["exposure_days"] = h["EXPTIME"] / 86400
        if diagnostics is not None:
            # Alternatives are correlated reductions. Keep their own grids and native
            # status codes, so interpolation can never become independent evidence.
            arrays = {"BAR_BJD_TDB": t, "BAR_STATUS": np.array(table.data["STATUS"])}
            for key in measured:
                arrays["BAR_" + key] = np.array(table.data[key])
            for ext in alternatives:
                alt = hdus[ext]
                arrays[ext + "_BJD_TDB"] = (
                    np.array(alt.data["DATEBARTT"], dtype=float) + 2400000.0
                )
                for key in alt.columns.names:
                    if key.startswith(("WHITEFLUX", "STATUS", "T_EXP")):
                        arrays[ext + "_" + key] = np.array(alt.data[key])
            diagnostics.mkdir(parents=True, exist_ok=True)
            destination = diagnostics / (Path(product["url"]).stem + ".npz")
            np.savez_compressed(destination, **arrays)
            meta["diagnostic_file"] = destination.name
            meta["diagnostic_sha256"] = hashlib.sha256(
                destination.read_bytes()
            ).hexdigest()
        return (t, f, None, flags), meta


def screen(rows, target, cache, diagnostics=None):
    """Blind training search plus fixed-ephemeris tests on later observing dates."""
    import search
    import world_observations as world

    raw = []
    receipts = []
    for p in rows:
        if p["separation_arcsec"] > 2:
            continue
        path = world.fetch(p["url"], cache, 64 * 1024**2)
        series, meta = read_product(path, p, target, diagnostics)
        good = series[3] == 0
        t, f = series[0][good], series[1][good]
        raw.append((t, f))
        receipts.append(
            {
                "url": p["url"],
                "sha256": search.file_hash(path),
                "rows_read": len(series[0]),
                "rows_used": len(t),
                **meta,
                "start_bjd_tdb": float(t[0]),
                "end_bjd_tdb": float(t[-1]),
                "error_model": "First-difference MAD, separately estimated per product and chronological fold",
            }
        )
    if not raw:
        raise ValueError("No eligible CoRoT flux products")
    unique_epochs = np.unique(np.concatenate([t for t, _ in raw]))
    split = float(np.quantile(unique_epochs, 0.75))
    parts = []
    for t, f in raw:
        for keep in (t < split, t >= split):
            if keep.sum() < 10:
                continue
            time, flux, noise, _ = search.prepare(
                (t[keep], f[keep], None, None), 1.5, 10
            )
            parts.append((time, flux, noise))
    if not parts:
        return {"products": receipts, "status": "insufficient"}
    t, y, dy = [np.concatenate([s[i] for s in parts]) for i in range(3)]
    indices = np.unique(t, return_index=True)[1]
    t, y, dy = t[indices], y[indices], dy[indices]
    train = t < split
    if train.sum() < 100 or (~train).sum() < 30 or np.ptp(t[train]) < 4:
        return {"products": receipts, "status": "insufficient"}
    # Co-add training exposures in 10-minute bins before BLS to avoid spending
    # the period-grid evaluations on oversampled points. Held-out flux remains native.
    bins = np.unique(np.floor((t[train] - t[0]) * 144), return_inverse=True)[1]
    w = 1 / dy[train] ** 2
    W = np.bincount(bins, weights=w)
    tt = np.bincount(bins, weights=t[train] * w) / W
    yy = np.bincount(bins, weights=y[train] * w) / W
    origin = float(tt[0])
    tt -= origin
    model = BoxLeastSquares(tt, yy, dy=1 / np.sqrt(W))
    upper = min(60.0, np.ptp(tt) / 2)
    lower = 0.45
    freq = np.linspace(
        1 / upper, 1 / lower, min(16000, max(5000, int(np.ptp(tt) ** 2 / 0.04)))
    )
    periods = 1 / freq[::-1]
    durations = [0.04, 0.08, 0.14, 0.21]

    def evaluate(brighten):
        bls = BoxLeastSquares(tt, 2 - yy, dy=1 / np.sqrt(W)) if brighten else model
        fit = bls.power(periods, durations, oversample=5)
        rank = np.argsort(fit.power)[::-1]
        peaks = []
        for i in rank:
            p = float(fit.period[i])
            if any(abs(1 / p - 1 / v["period_days"]) < 0.6 / np.ptp(tt) for v in peaks):
                continue
            e = origin + float(fit.transit_time[i])
            d = float(fit.duration[i])
            th = t[~train]
            yh = y[~train]
            phase = ((th - e) / p + 0.5) % 1 - 0.5
            cycles = np.floor((th - e) / p + 0.5).astype(np.int64)
            dips = []
            for k in np.unique(cycles):
                c = cycles == k
                inside = c & (np.abs(phase) * p <= d * 0.48)
                pre = c & (phase * p < -d * 0.65) & (phase * p >= -d * 2)
                post = c & (phase * p > d * 0.65) & (phase * p <= d * 2)
                if min(inside.sum(), pre.sum(), post.sum()) >= 2:
                    diff = (np.median(yh[pre]) + np.median(yh[post])) * 0.5 - np.median(
                        yh[inside]
                    )
                    dips.append(float(-diff if brighten else diff))
            peaks.append(
                {
                    "period_days": p,
                    "epoch_bjd_tdb": e,
                    "duration_hours": d * 24,
                    "training_depth_ppm": float(fit.depth[i]) * 1e6,
                    "heldout_sampled_cycles": len(dips),
                    "heldout_same_direction_cycles": int(sum(z > 0 for z in dips)),
                    "heldout_median_depth_ppm": float(np.median(dips) * 1e6)
                    if dips
                    else None,
                }
            )
            if len(peaks) == (1 if brighten else 4):
                break
        return peaks

    return {
        "products": receipts,
        "status": "screened",
        "unique_samples": len(t),
        "training_samples": int(train.sum()),
        "holdout_samples": int((~train).sum()),
        "holdout_start_bjd_tdb": float(t[~train][0]),
        "period_range_days": [lower, upper],
        "trial_periods": len(periods),
        "transit_hypotheses": evaluate(False),
        "brightening_diagnostic": evaluate(True),
        "confirmation": "not established",
        "scope": "Blind BLS of four distinct training peaks with fixed epochs on the final quarter of native cadences. The inverted-flux brightening search is a systematic/variability diagnostic. Neighbouring blends, instrumental periods and published signals require independent checks.",
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--id", type=int, required=True)
    p.add_argument("--cache", type=Path, default=Path("corot-cache"))
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--diagnostics-dir",
        type=Path,
        help="Export original colour, flux scatter, background, centroid and alternate white-light reductions with their own timestamps and status flags as NPZ files.",
    )
    a = p.parse_args()
    target = {"id": f"corot-{a.id}"}
    rows, url, sha = lookup(target)
    if not rows:
        raise SystemExit("No archived observations for this CoRoT ID")
    target.update(ra=rows[0]["ra"], dec=rows[0]["dec"])
    result = {
        "target": target,
        "query": url,
        "query_sha256": sha,
        "manual": DOC,
        "code_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "checked_at": datetime.now(UTC).isoformat(),
        **screen(rows, target, a.cache, a.diagnostics_dir),
    }
    a.output.parent.mkdir(exist_ok=True, parents=True)
    a.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
