"""Read KOA Level 2 KPF stellar velocities with source, timing and calibration checks."""

import argparse
import csv
import hashlib
import io
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

import numpy as np
from astropy import units as u
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.io import fits
from astropy.time import Time
from astropy.utils import iers
from koa_hires import TAP
from specialist_archives import (
    csv_rows,
    get,
    normalized_name,
    quote_sql,
    read_bytes,
    tap_url,
)

OBS_ID = re.compile(r"KP\.\d{8}\.\d{5}\.\d{2}\.fits")
SITE = EarthLocation.from_geodetic(-155.4783 * u.deg, 19.8283 * u.deg, 4145 * u.m)
DOWNLOAD = "https://koa.ipac.caltech.edu/cgi-bin/KoaAPI/nph-dnloadL1data"
GUIDE = "https://koa.ipac.caltech.edu/UserGuide/KPF/reduced_data.html"
FORMAT = "https://kpf-pipeline.readthedocs.io/en/stable/info/data_format.html"
iers.conf.auto_download = False


def reduced_index(ids, cache):
    """Check both the aggregate count and all returned FITS rows for every batch."""
    fields = ["koaid", "filehand", "ingesttype", "filetype", "description"]

    def scan(group):
        s = {"queries": [], "responses": []}
        where = (
            "koaid IN ("
            + ",".join(map(quote_sql, group))
            + ") AND filetype='FITS' AND ingesttype='lev2'"
        )
        start = " FROM koa_reduced_data WHERE " + where
        count = csv_rows(
            get(s, tap_url(TAP, "SELECT COUNT(*) AS n" + start), "text/csv", cache),
            ["n"],
        )
        if len(count) != 1 or not count[0]["n"].isdigit():
            raise ValueError("Invalid KOA reduced product count")
        expected = int(count[0]["n"])
        rows = []
        if expected:
            url = (
                tap_url(TAP, "SELECT " + ",".join(fields) + start)
                + "&MAXREC="
                + str(expected + 1)
            )
            rows = csv_rows(get(s, url, "text/csv", cache), fields)
            if (
                len(rows) != expected
                or any(r["koaid"] not in group for r in rows)
                or len({r["filehand"] for r in rows}) != expected
            ):
                raise ValueError(
                    "KOA reduced index changed, contains duplicates or was truncated"
                )
        return rows, s["responses"]

    groups = [ids[j : j + 64] for j in range(0, len(ids), 64)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        batches = list(pool.map(scan, groups))
    return [r for items, _ in batches for r in items], [
        r for _, qs in batches for r in qs
    ]


def access_url(row):
    key = row["koaid"]
    stem = key.removesuffix(".fits")
    path = row["filehand"]
    if (
        not OBS_ID.fullmatch(key)
        or not path.startswith("/KPF/")
        or "/lev2/" not in path
        or ".." in path.split("/")
        or path.split("/")[-2:] != [stem, stem + "_L2.fits"]
    ):
        raise ValueError("Unexpected KPF L2 file handle")
    return (
        DOWNLOAD
        + "?"
        + urlencode({"instrument": "KPF", "koaid": key, "filehand": path})
    )


def flag(h, key):
    return h.get(key) in (1, True, "T", "1")


def extract(buf, koaid, target):
    if not buf.startswith(b"SIMPLE  ="):
        raise ValueError("Archive response is not a FITS science product")
    with fits.open(io.BytesIO(buf), memmap=False) as hdus:
        h = hdus[0].header
        if (
            h.get("KOAID") != koaid
            or str(h.get("DATALVL")) != "2"
            or (h.get("INSTRUME"), h.get("IMTYPE"), h.get("SCI-OBJ"))
            != ("KPF", "Object", "Target")
        ):
            raise ValueError("Mismatched exposure, data level or science-fibre source")
        if h.get("GAIAID") != target["fits_gaia_id"] or normalized_name(
            h.get("TARGNAME")
        ) not in {normalized_name(a) for a in target["aliases"]}:
            raise ValueError("FITS Gaia or stellar target identifier disagrees")
        coord = SkyCoord(target["ra"], target["dec"], unit="deg")
        pt = SkyCoord(h["TARGRA"], h["TARGDEC"], unit=(u.hourangle, u.deg))
        if pt.separation(coord).arcsec > 5:
            raise ValueError("Target catalogue coordinates disagree")
        rv = hdus["RV"]
        if len(rv.data) < 5 or not {
            "RV",
            "RV error",
            "CCFBJD",
            "Bary_RVC",
            "CCF Weights",
        } <= set(rv.columns.names):
            raise ValueError("Expected a populated order-level KPF RV table")
        if not flag(h, "TIMCHKL2") or not flag(h, "DATAPRL2"):
            raise ValueError("L2 data or pipeline timing QC failed")
        # CCFRVC is the calibration-fibre velocity in these products. Enforce
        # physical semantics using the producer's column comments for this version.
        if (
            "sci fibers" not in h.comments["CCFRV"].lower()
            or "(km/s)" not in h.comments["CCFRV"].lower()
            or "km/s" not in h.comments["CCFERV"].lower()
        ):
            raise ValueError("Unrecognized stellar velocity or uncertainty convention")
        if any(
            "bary-corrected" not in rv.header.comments[k].lower()
            for k in ("CCD1RV", "CCD2RV")
        ):
            raise ValueError("The stellar correction frame is ambiguous")
        x, err, jd, bc = [float(h[k]) for k in ("CCFRV", "CCFERV", "CCFBJD", "CCFBCV")]
        ccd = [float(rv.header[k]) for k in ("CCD1RV", "CCD2RV")]
        if (
            not all(math.isfinite(v) for v in (x, err, jd, bc, *ccd))
            or not 0 < err < 10
            or not min(ccd) - 1e-6 <= x <= max(ccd) + 1e-6
        ):
            raise ValueError("Invalid two-detector stellar RV, error or epoch")
        t = Time(h["DATE-MID"], scale="utc", location=SITE)
        mid = (t.tdb + t.light_travel_time(coord)).jd
        offset_s = float((jd - mid) * 86400)
        bc_offset_ms = float(
            bc * 1000 - coord.radial_velocity_correction(obstime=t).to_value(u.m / u.s)
        )
        sec = float(
            (Time(h["DATE-END"], scale="utc") - Time(h["DATE-BEG"], scale="utc")).sec
        )
        table_times = np.asarray(rv.data["CCFBJD"], float)
        if (
            not 0 < sec < 7200
            or abs(offset_s) > sec / 2 + 5
            or abs(bc_offset_ms) > 100
            or not np.any(
                np.isfinite(table_times) & (abs(table_times - jd) < sec / 86400)
            )
        ):
            raise ValueError(
                "Reported epoch/Earth correction inconsistent with exposure time or order data"
            )
        qc = {k: h[k] for k in h if h.comments[k].startswith("QC:")}
        risk = [
            k
            for k in (
                "NOTJUNK",
                "GOODREAD",
                "NTPGOOD",
                "GUIDGOOD",
                "GUIDSAT",
                "POS2DSNR",
                "WLSL1",
                "OLDWLS",
                "OLDWLS2",
                "MONOTWLS",
                "ISGOOD",
            )
            if not flag(h, k)
        ]
        if not flag(h, "DRFTCOR"):
            risk.append("no_verified_drift_correction")
        return {
            "koaid": koaid,
            "fits_target": h["TARGNAME"],
            "gaia_id": h["GAIAID"],
            "pipeline_tag": h["DRPTAG"],
            "time_bjd_tdb": jd,
            "rv_ms": x * 1000,
            "formal_rv_error_ms": err * 1000,
            "detector_rvs_ms": [1000 * v for v in ccd],
            "barycentric_correction_ms": bc * 1000,
            "midpoint_difference_seconds": offset_s,
            "earth_correction_difference_ms": bc_offset_ms,
            "utc_midpoint": h["DATE-MID"],
            "exposure_seconds": sec,
            "wavelength_drift_applied": flag(h, "DRFTCOR"),
            "qc": qc,
            "screen_exclusion_reasons": risk,
            "eligible_exposure": not risk,
        }


def run(manifest, cache, output):
    m = json.loads(manifest.read_text())
    ids = m["koaids"]
    if (
        not ids
        or len(set(ids)) != len(ids)
        or not all(OBS_ID.fullmatch(v) for v in ids)
    ):
        raise ValueError("Expected unique native KPF exposure identifiers")
    metadata, queries = reduced_index(ids, cache)
    l2 = sorted(
        (r for r in metadata if r["filehand"].endswith("_L2.fits")),
        key=lambda r: r["koaid"],
    )
    rows = []
    failed = []
    for r in l2:
        url = access_url(r)
        try:
            buf, when = read_bytes(url, "application/fits", cache)
            record = extract(buf, r["koaid"], m["target"])
            rows.append(
                {
                    **record,
                    "download": url,
                    "filehand": r["filehand"],
                    "sha256": hashlib.sha256(buf).hexdigest(),
                    "downloaded_at": when,
                }
            )
        except (OSError, KeyError, ValueError, IndexError) as e:
            failed.append({"koaid": r["koaid"], "download": url, "error": str(e)})
    nights = {r["utc_midpoint"][:10] for r in rows}
    report = {
        "target": m["target"],
        "reviewed_at": datetime.now(UTC).isoformat(),
        "input_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "code_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "input_exposures": len(ids),
        "koaid_with_reduced_fits": len({r["koaid"] for r in metadata}),
        "indexed_level2_velocity_products": len(l2),
        "measured_exposures": len(rows),
        "utc_dates": len(nights),
        "quality_eligible_exposures": sum(r["eligible_exposure"] for r in rows),
        "reference_frame": "Stellar cross-correlation velocity CCFRV is barycentric, in km/s on disk. CCFERV is its formal pipeline uncertainty. Reported table values are converted to m/s; no additional Earth-motion correction is applied.",
        "interpretation": "Detector velocities can have different zero points. Formal errors exclude instrumental systematics. KPF pipeline quality flags and absent drift corrections must be assessed before using an epoch in a candidate search.",
        "period_search": "Not run. These archival measurements are available for inspection.",
        "sources": [GUIDE, FORMAT],
        "retrieval_provenance": queries,
        "measurements": rows,
        "rejected_products": failed,
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "velocity-report.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n"
    )
    with (output / "pipeline-velocities.csv").open("w", newline="") as f:
        fields = [
            "koaid",
            "time_bjd_tdb",
            "rv_ms",
            "formal_rv_error_ms",
            "eligible_exposure",
            "screen_exclusion_reasons",
            "pipeline_tag",
            "download",
            "sha256",
        ]
        w = csv.DictWriter(f, fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(
                {
                    **r,
                    "screen_exclusion_reasons": " | ".join(
                        r["screen_exclusion_reasons"]
                    ),
                }
            )
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--cache", type=Path, default=Path("kpf-cache"))
    a = p.parse_args()
    rep = run(a.manifest, a.cache, a.output)
    print(
        json.dumps(
            {
                k: rep[k]
                for k in (
                    "input_exposures",
                    "indexed_level2_velocity_products",
                    "measured_exposures",
                    "quality_eligible_exposures",
                )
            }
        )
    )


if __name__ == "__main__":
    main()
