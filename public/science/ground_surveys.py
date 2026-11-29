#!/usr/bin/env python3
"""Screen native NASA SuperWASP and KELT products, resumably, in archive key order."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import astropy
import ground_hypotheses as hypotheses
import numpy as np

HOST = "https://exoplanetarchive.ipac.caltech.edu"
TAP = HOST + "/TAP/sync"
KELT_MANIFEST = HOST + "/bulk_data_download/KELT_wget.tar.gz"
TABLES = {"kelt": "kelttimeseries", "superwasp": "superwasptimeseries"}
ORDER = {
    "kelt": ("kelt_sourceid", "kelt_orientation", "proc_type", "kelt_proc_version"),
    "superwasp": ("sourceid",),
}
EXTRA = {
    "kelt": "kelt_field,bjdstart,bjdstop,median,mean,minvalue,maxvalue",
    "superwasp": "tile,hjdstart,hjdstop",
}
FILE = re.compile(
    rb"/KELT2/(\d{3}/\d{3}/\d{2})/(KELT_([NS]\d{2})_lc_(\d+)_V(\d+)_(east|west)_(raw|tfa)_lc\.tbl)'"
)
KELT_ID = re.compile(r"KELT_([NS]\d{2})_lc_(\d+)_V(\d+)_(east|west)")
WASP_ID = re.compile(r"1SWASP J\d{6}\.\d{2}[+-]\d{6}\.\d")
METHOD = (
    "Ground photometry v2; frozen multi-period BLS, residual and sparse-event screens"
)


def archive_literal(value):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 100
        or not re.fullmatch(r"[A-Za-z0-9+_. -]+", value)
    ):
        raise ValueError("Invalid archive identifier")
    return "'" + value + "'"


def row_key(survey, row):
    return "|".join(row[col] for col in ORDER[survey])


def native_page(survey, predicate, after, limit):
    """One extra row distinguishes a local work budget from a fully scanned partition."""
    if not 1 <= limit <= 32:
        raise ValueError("Choose 1 to 32 products per checkpoint")
    cols = ORDER[survey]
    if after:
        values = after.split("|")
        if len(values) != len(cols):
            raise ValueError("Invalid cursor field count")
        terms = []
        for i, col in enumerate(cols):
            conditions = [cols[j] + "=" + archive_literal(values[j]) for j in range(i)]
            conditions.append(col + ">" + archive_literal(values[i]))
            terms.append("(" + " AND ".join(conditions) + ")")
        predicate = "(" + predicate + ") AND (" + " OR ".join(terms) + ")"
    query = (
        f"SELECT TOP {limit + 1} {','.join(cols)},ra,dec,npts,{EXTRA[survey]} "
        f"FROM {TABLES[survey]} WHERE {predicate} ORDER BY {','.join(cols)}"
    )
    url = TAP + "?" + urlencode({"query": query, "format": "json"})
    with urlopen(
        Request(url, headers={"Accept": "application/json"}), timeout=90
    ) as response:
        rows = json.load(response)
    if not isinstance(rows, list) or len(rows) > limit + 1:
        raise ValueError("Unexpected TAP result")
    keys = [tuple(r[c] for c in cols) for r in rows]
    if keys != sorted(set(keys)) or (
        after and keys and keys[0] <= tuple(after.split("|"))
    ):
        raise ValueError(
            "Archive returned duplicate, unordered, or stale product identifiers"
        )
    following = rows[limit] if len(rows) > limit else None
    return rows[:limit], following is None, url, following


def fetch(url, path, limit):
    if path.is_file():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            with urlopen(
                Request(
                    url, headers={"User-Agent": "OpenExoplanetAgents/ground-surveys"}
                ),
                timeout=120,
            ) as response:
                if response.status != 200:
                    raise OSError(
                        f"Expected a complete archive product, received HTTP {response.status}"
                    )
                n = 0
                while chunk := response.read(256 * 1024):
                    n += len(chunk)
                    if n > limit:
                        raise ValueError("Product exceeds download size budget")
                    stream.write(chunk)
                if not n or (
                    response.headers.get("Content-Length")
                    and int(response.headers["Content-Length"]) != n
                ):
                    raise OSError("Incomplete archive product")
            stream.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return path


def kelt_code(number, version, orientation, reduction):
    return (
        (int(number) * 1000 + int(version)) * 2 + int(orientation == "west")
    ) * 2 + int(reduction == "tfa")


def kelt_field_index(cache, field):
    """Index only the leased field; archive scripts are read as URL lists, never executed."""
    if not re.fullmatch(r"[NS]\d{2}", field):
        raise ValueError("Invalid KELT field")
    dest = cache / ("kelt-manifest-v1-" + field + ".sqlite")
    if dest.is_file():
        return dest
    archive = fetch(KELT_MANIFEST, cache / "KELT_wget.tar.gz", 180_000_000)
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
        out = Path(tmp.name)
    try:
        with sqlite3.connect(out) as conn, tarfile.open(archive, "r|gz") as tar:
            conn.execute(
                "CREATE TABLE files(seq INTEGER PRIMARY KEY, key INTEGER NOT NULL, shard INTEGER NOT NULL)"
            )
            for member in tar:
                if (
                    Path(member.name).name != f"KELT_{field}_wget.bat"
                    or not member.isfile()
                ):
                    continue

                def records(member=member):
                    for line in tar.extractfile(member):
                        if not line.startswith(b"wget"):
                            continue
                        match = FILE.search(line)
                        if not match or match[3].decode() != field:
                            raise ValueError(
                                f"Unexpected KELT manifest entry in {field}"
                            )
                        key = kelt_code(
                            match[4], match[5], match[6].decode(), match[7].decode()
                        )
                        yield key, int(match[1].replace(b"/", b""))

                conn.executemany("INSERT INTO files(key,shard) VALUES(?,?)", records())
                break
            if not conn.execute("SELECT 1 FROM files LIMIT 1").fetchone():
                raise ValueError(
                    f"Official KELT manifest contains no products for {field}"
                )
            conn.execute("CREATE INDEX by_key ON files(key)")
        os.replace(out, dest)
    finally:
        out.unlink(missing_ok=True)
    return dest


def kelt_urls(cache, row):
    """Orientations can have different instrument IDs under the same TAP source ID."""
    match = KELT_ID.fullmatch(row["kelt_sourceid"])
    if (
        not match
        or match[1] != row["kelt_field"]
        or int(match[3]) != int(row["kelt_proc_version"][1:])
    ):
        raise ValueError("KELT field/version mismatch")
    field, number, version, native_orientation = match.groups()
    orientation, reduction = row["kelt_orientation"], row["proc_type"]
    if orientation not in ("east", "west") or reduction not in ("raw", "tfa"):
        raise ValueError("Unsupported KELT product type")
    db = kelt_field_index(cache, field)
    with sqlite3.connect(db) as conn:
        canonical = kelt_code(number, version, native_orientation, reduction)
        if orientation == native_orientation:
            items = conn.execute(
                "SELECT key,shard FROM files WHERE key=?", (canonical,)
            ).fetchall()
        else:
            # The archive groups the two mount orientations and both reductions in its
            # published download list. TAP extrema and brightness statistics disambiguate.
            anchors = conn.execute(
                "SELECT seq FROM files WHERE key IN (?,?)",
                (canonical & ~1, canonical | 1),
            ).fetchall()
            items = []
            if anchors:
                # Archive order is east raw/TFA, west raw/TFA. Stop at the next
                # source boundary rather than downloading neighboring stars.
                seqs = [item[0] for item in anchors]
                if native_orientation == "east":
                    neighbors = conn.execute(
                        "SELECT key,shard FROM files WHERE seq>? ORDER BY seq LIMIT 2",
                        (max(seqs),),
                    )
                else:
                    neighbors = conn.execute(
                        "SELECT key,shard FROM files WHERE seq<? ORDER BY seq DESC LIMIT 2",
                        (min(seqs),),
                    )
                for code, shard in neighbors:
                    if (code // 2) % 2 != int(orientation == "west"):
                        break
                    items.append((code, shard))
    urls = []
    for code, shard in dict.fromkeys(items):
        if code % 2 != int(reduction == "tfa") or (code // 2) % 2 != int(
            orientation == "west"
        ):
            continue
        file_version, physical = (code // 4) % 1000, (code // 4) // 1000
        if file_version != int(version):
            continue
        bits = f"{shard:08d}"
        name = f"KELT_{field}_lc_{physical:06d}_V{file_version:02d}_{orientation}_{reduction}_lc.tbl"
        urls.append(f"{HOST}/data/ETSS/KELT2/{bits[:3]}/{bits[3:6]}/{bits[6:]}/{name}")
    if not urls:
        raise ValueError("Native KELT source has no matching manifest product")
    return urls


def wasp_url(row):
    if not re.fullmatch(r"tile\d{6}", row["tile"]) or not WASP_ID.fullmatch(
        row["sourceid"]
    ):
        raise ValueError("Invalid SuperWASP source or tile identifier")
    name = row["sourceid"].replace(" ", "_") + "_lc.tbl"
    return f"{HOST}/data/ETSS/SuperWASP/TBL/DR1/{row['tile']}/{quote(name, safe='+')}"


def parse_product(path, survey):
    keys = (
        ("HJD", "TAMFLUX2", "TAMFLUX2_ERR", "FLAG")
        if survey == "superwasp"
        else ("TIME", "MAG", "MAG_ERR")
    )
    columns = None
    data, header = [], {}
    with path.open("r", encoding="ascii") as src:
        for line in src:
            if line.startswith("\\"):
                if "=" in line:
                    name, value = line[1:].split("=", 1)
                    header[name.strip()] = value.strip().strip("'\x22")
            elif line.startswith("|"):
                if columns is None:
                    names = [
                        s.strip().upper() for s in line.strip().strip("|").split("|")
                    ]
                    columns = [names.index(k) for k in keys]
            elif line.strip():
                if columns is None:
                    raise ValueError("Missing IPAC column definitions")
                cells = line.split()
                if len(cells) <= max(columns):
                    raise ValueError("Incomplete IPAC observation row")
                data.append(
                    [
                        np.nan
                        if cells[j].lower() in ("null", "nan", "---")
                        else float(cells[j])
                        for j in columns
                    ]
                )
    if not data:
        raise ValueError("Archive file contains no finite-length observation table")
    return header, np.asarray(data, dtype=float).T


def matches(row, survey, url, header, data):
    t, value = data[:2]
    if len(t) != int(row["npts"]) or not np.isfinite(t).any():
        return False
    if survey == "superwasp":
        if url != wasp_url(row) or header.get("OBJNAME") != row["sourceid"]:
            return False
        observed = np.array([np.nanmin(t), np.nanmax(t)])
        declared = np.array([row["hjdstart"], row["hjdstop"]], dtype=float)
        aligned = np.isclose(observed, declared, rtol=0, atol=0.00002)
        if aligned.all():
            return True
        # The header/TAP interval can extend beyond the recorded exposures
        # (e.g. tile246054). Keep this alternate identity check independent of
        # any transit fit. Reject truncation, another star, and stale headers.
        try:
            coordinates = [float(header[k]) for k in ("RA_OBJ", "DEC_OBJ")]
            header_interval = [float(header[k]) for k in ("HJD_START", "HJD_STOP")]
            header_count = int(header["NUMRECORDS"])
        except (KeyError, ValueError, TypeError):
            return False
        return bool(
            aligned.any()
            and np.isfinite(t).all()
            and declared[0] - 0.00002
            <= observed[0]
            <= observed[1]
            <= declared[1] + 0.00002
            and header_count == len(t)
            and np.allclose(coordinates, [row["ra"], row["dec"]], rtol=0, atol=0.000002)
            and np.allclose(header_interval, declared, rtol=0, atol=0.00002)
        )
    expected = url.rsplit("/", 1)[1].replace("_lc.tbl", ".dat")
    # The official N02 TFA files also say INPUT_TYPE="RAW". The INPUT_FILE
    # basename explicitly names the reduction; its TAP statistics must agree.
    if Path(header.get("INPUT_FILE", "")).name != expected:
        return False
    if not np.isfinite(value).any():
        return False
    return np.allclose(
        [np.nanmin(t), np.nanmax(t)],
        [row["bjdstart"], row["bjdstop"]],
        rtol=0,
        atol=0.00002,
    ) and np.allclose(
        [np.nanmedian(value), np.nanmean(value), np.nanmin(value), np.nanmax(value)],
        [row[k] for k in ("median", "mean", "minvalue", "maxvalue")],
        rtol=0,
        atol=0.00006,
    )


def resolve(cache, survey, row):
    urls = [wasp_url(row)] if survey == "superwasp" else kelt_urls(cache, row)
    found = []
    for url in urls:
        path = (
            cache / "light-curves" / (hashlib.sha256(url.encode()).hexdigest() + ".tbl")
        )
        fetch(url, path, 180_000_000)
        try:
            header, data = parse_product(path, survey)
        except (ValueError, UnicodeError):
            path.unlink(missing_ok=True)
            raise
        if matches(row, survey, url, header, data):
            found.append((url, path, data))
        else:
            # A well-formed but truncated cached curve must be downloadable again.
            path.unlink(missing_ok=True)
    if len(found) != 1:
        raise ValueError(
            f"Required one native product matching TAP identity and statistics, found {len(found)}"
        )
    return found[0]


def screen(survey, row, data, *, data_groups=None, calibration=None):
    t, v, e = data[:3]
    valid = np.isfinite(t) & np.isfinite(v) & np.isfinite(e) & (e > 0)
    report = {"archive_rows": len(t), "method": METHOD}
    if survey == "superwasp":
        valid &= (v > 0) & np.isin(data[3], [0, 32])
        report.update(
            time_system="HJD_UTC",
            photometry="TAMFLUX2 in micro-Vega; FLAG 32 corrected, FLAG 0 uses pipeline flux",
            corrected_rows=int((data[3] == 32).sum()),
            uncorrected_rows=int((data[3] == 0).sum()),
        )
    else:
        # Some KELT-South products include dates in the 1990s, before either
        # telescope existed. Use conservative calendar-year deployment bounds.
        earliest = 2454466.5 if row["kelt_field"].startswith("S") else 2453005.5
        report["pre_deployment_rows"] = int(np.sum(np.isfinite(t) & (t < earliest)))
        valid &= t >= earliest
        report.update(
            time_system=(
                "archive JD_TT"
                if row["kelt_field"] == "N04"
                else "approximate field-center archive BJD"
                if row["kelt_field"] == "N02"
                else "archive BJD"
            ),
            photometry=f"KELT {row['kelt_orientation']} {row['proc_type']} magnitudes; MAG_ERR propagated to relative flux",
        )
    t, v, e = t[valid], v[valid], e[valid]
    order = np.argsort(t, kind="stable")
    t, v, e = t[order], v[order], e[order]
    first = np.r_[True, np.diff(t) > 0] if len(t) else []
    t, v, e = t[first], v[first], e[first]
    report.update(
        samples=len(t),
        discarded=int(len(data[0]) - len(t)),
        first_archive_day=float(t[0]) if len(t) else None,
        last_archive_day=float(t[-1]) if len(t) else None,
    )
    nights = np.unique(np.floor(t))
    if len(t) < 9:
        return dict(
            report,
            status="insufficient",
            sparse_events=[],
            detail="Fewer than nine usable timestamps for a locally bracketed dimming.",
        )
    split = nights[int(0.75 * len(nights))]
    train = t < split
    sufficient = (
        len(t) >= 100
        and len(nights) >= 12
        and train.sum() >= 60
        and (~train).sum() >= 20
        and np.ptp(t[train]) >= 4
    )
    normalization = train if sufficient else np.ones(len(t), dtype=bool)
    median = np.median(v[normalization])
    if calibration is not None:
        groups = data_groups[valid][order][first]
        median = np.empty_like(v)
        offsets = {}
        for group in np.unique(groups):
            ts, mags, errs = calibration[group]
            baseline = (
                (ts < (split if sufficient else np.inf))
                & (ts >= earliest)
                & np.isfinite(mags)
                & np.isfinite(errs)
                & (errs > 0)
            )
            if np.count_nonzero(baseline) < 5:
                return dict(
                    report,
                    status="insufficient",
                    detail=f"Fewer than five baseline calibration points for {group}.",
                )
            center = float(np.median(mags[baseline]))
            median[groups == group] = center
            offsets[str(group)] = {
                "median_mag": center,
                "training_points": int(np.count_nonzero(baseline)),
            }
        report["training_calibration"] = offsets
    if survey == "kelt":
        f = np.power(10, -0.4 * (v - median))
        sigma = np.log(10) / 2.5 * f * e
    else:
        f, sigma = v / median, e / median
    if sufficient:
        f, sigma, report["baseline_model"] = hypotheses.remove_slow_trend(
            t, f, sigma, train
        )
    noise_floor = max(
        1e-7,
        float(1.4826 * np.median(abs(f[normalization] - np.median(f[normalization])))),
    )
    sigma = np.maximum(sigma, noise_floor)
    if not sufficient:
        return dict(
            report,
            status="insufficient",
            sparse_events=hypotheses.sparse_search(t, f, sigma),
            detail="Insufficient chronological training or holdout coverage for a periodic screen.",
        )
    periodic = hypotheses.periodic_search(t, f, sigma, train, noise_floor)
    passed = any(p["passes_locked_screen"] for p in periodic["tested_peaks"])
    # Remove supported periodic signals and strong repeating solar-day systematics
    # from the sparse-event queue, preserving the original measurements.
    explained = [
        p
        for p in periodic["tested_peaks"]
        if p["passes_locked_screen"]
        or (
            p["near_solar_or_sidereal_alias"]
            and p["passes_training_screen"]
            and p["locked_holdout"]["event_score"] >= 3.5
        )
    ]
    sparse = hypotheses.sparse_search(t, f, sigma, explained)
    return dict(
        report,
        **periodic,
        status="lead" if passed else "screened",
        detail="Passed locked later-event screen; host and novelty vetting required."
        if passed
        else "Screened within the reported grids; no retained locked periodic lead.",
        train_samples=int(train.sum()),
        holdout_samples=int((~train).sum()),
        train_nights=int((nights < split).sum()),
        holdout_nights=int((nights >= split).sum()),
        holdout_start_archive_day=float(split),
        training_noise_floor_relative=noise_floor,
        discovery_clip_noise_sigma=12,
        sparse_events=sparse,
    )


def followup_hypotheses(science):
    retained = []
    alias_added = False
    for p in science.get("tested_peaks", []):
        alias = p.get("alias_followup", False) and not alias_added
        if not p["passes_locked_screen"] and not alias:
            continue
        retained.append(
            {
                "kind": "window_alias" if alias else "periodic",
                "period_days": p["period_days"],
                "epoch_archive_day": p["epoch_archive_day"],
                "duration_hours": p["duration_hours"],
                "depth_ppm": p["depth_ppm"],
                "time_system": science["time_system"],
                "timing_uncertainty": "uncalibrated",
                "holdout_events": p["locked_holdout"]["sampled_events"],
                "holdout_event_score": p["locked_holdout"]["event_score"],
                "detail": "Strong dips repeat near the ground observing cadence. Test the frozen forecast with another instrument or longitude."
                if alias
                else "Locked later-event recovery. Check catalog ephemerides, host position, activity and independent photometry.",
            }
        )
        alias_added |= alias
    events = science.get("sparse_events") or []
    if events:
        # Two similar, widely separated dips are useful for an independent
        # prediction search, but their separation alone does not determine P.
        pair = (
            len(events) == 2
            and events[1]["epoch_archive_day"] - events[0]["epoch_archive_day"] > 1
            and max(e["depth_ppm"] for e in events)
            <= 2 * min(e["depth_ppm"] for e in events)
            and max(e["duration_hours"] for e in events)
            <= 2 * min(e["duration_hours"] for e in events)
        )
        groups = [events] if pair else [[e] for e in events]
        for group in groups:
            first = group[0]
            retained.append(
                {
                    "kind": "event_pair" if len(group) == 2 else "single_event",
                    "epoch_archive_day": first["epoch_archive_day"],
                    "event_epochs": [e["epoch_archive_day"] for e in group],
                    "duration_hours": first["duration_hours"],
                    "depth_ppm": first["depth_ppm"],
                    "time_system": science["time_system"],
                    "n_inside": sum(e["n_inside"] for e in group),
                    "score": min(e["score"] for e in group),
                    "detail": "Locally bracketed dimming. Check neighbouring apertures and simultaneous field stars; seek another event in independent photometry using a common time standard.",
                }
            )
    return retained


def equivalent_hypothesis(h, k):
    if k["kind"] != h["kind"] or k["time_system"] != h["time_system"]:
        return False
    tolerance = max(k["duration_hours"], h["duration_hours"]) / 24
    if h["kind"] in ("periodic", "window_alias"):
        p = h["period_days"]
        return (
            abs(p - k["period_days"]) < p * 0.001
            and abs(
                (h["epoch_archive_day"] - k["epoch_archive_day"] + p / 2) % p - p / 2
            )
            < tolerance
        )
    return len(h["event_epochs"]) == len(k["event_epochs"]) and all(
        abs(a - b) < tolerance for a, b in zip(h["event_epochs"], k["event_epochs"])
    )


def merge_hypotheses(*collections):
    retained = []
    for collection in collections:
        for h in collection:
            if not any(equivalent_hypothesis(h, k) for k in retained):
                retained.append(h)
    signals = [h for h in retained if h["kind"] == "periodic"]
    sparse = [h for h in retained if h["kind"] in ("single_event", "event_pair")][:2]
    alias = [h for h in retained if h["kind"] == "window_alias"][:1]
    return (signals[: 5 - len(sparse)] + sparse + alias)[:5]


def missing_wasp(survey, row, first):
    """Distinguish a verified missing native table from a transient download failure."""
    if survey != "superwasp" or first.code not in (404, 410):
        raise first
    url = wasp_url(row)
    if first.geturl() != url:
        raise first
    try:
        with urlopen(
            Request(url, headers={"Cache-Control": "no-cache", "Range": "bytes=0-0"}),
            timeout=60,
        ):
            pass
    except HTTPError as second:
        if second.code not in (404, 410) or second.geturl() != url:
            raise
        detail = f"Official source-specific SuperWASP table returned HTTP {first.code} and {second.code} on separate requests. No observations were screened."
        receipt = {
            "key": row_key(survey, row),
            "object_id": row["sourceid"],
            "ra": float(row["ra"]),
            "dec": float(row["dec"]),
            "data_url": url,
            "samples": 0,
            "status": "unavailable",
            "method": "SuperWASP native table availability verification",
            "detail": detail,
        }
        return receipt, {
            "archive_row": row,
            "data_url": url,
            "status": "unavailable",
            "samples": 0,
            "detail": detail,
            "http_statuses": [first.code, second.code],
        }
    raise OSError(
        "Archive availability changed between requests. Retry this native table."
    )


def measure(survey, row, cache):
    try:
        url, path, data = resolve(cache, survey, row)
    except HTTPError as error:
        return missing_wasp(survey, row, error)
    science = screen(survey, row, data)
    if survey == "superwasp":
        observed = [float(np.nanmin(data[0])), float(np.nanmax(data[0]))]
        declared = [row["hjdstart"], row["hjdstop"]]
        if not np.allclose(observed, declared, rtol=0, atol=0.00002):
            science["archive_window"] = {
                "declared_hjd_utc": declared,
                "observed_hjd_utc": observed,
                "identity_checks": "Exact source ID and URL, coordinates, table/header/TAP counts, header/TAP time limits; measured timestamps within advertised interval with at least one common endpoint.",
            }
    with path.open("rb") as src:
        sha = hashlib.file_digest(src, "sha256").hexdigest()
    receipt = {
        "key": row_key(survey, row),
        "object_id": row[ORDER[survey][0]],
        "ra": float(row["ra"]),
        "dec": float(row["dec"]),
        "data_url": url,
        "sha256": sha,
        "samples": science["samples"],
        "status": science["status"],
        "method": METHOD,
        "detail": science["detail"],
    }
    if "archive_window" in science:
        receipt["archive_window"] = science["archive_window"]
    followups = merge_hypotheses(followup_hypotheses(science))
    if followups:
        receipt["hypotheses"] = followups
    if receipt["status"] == "lead":
        attach_peak(receipt, science)
    return receipt, dict(archive_row=row, data_url=url, sha256=sha, **science)


def attach_peak(receipt, science):
    peak = science["best_peak"]
    holdout = peak["locked_holdout"]
    receipt.update(
        period_days=peak["period_days"],
        duration_hours=peak["duration_hours"],
        depth_ppm=peak["depth_ppm"],
        epoch_archive_day=peak["epoch_archive_day"],
        time_system=science["time_system"],
        holdout_events=holdout["sampled_events"],
        holdout_positive_events=holdout["positive_events"],
        holdout_event_score=holdout["event_score"],
        near_solar_or_sidereal_alias=peak["near_solar_or_sidereal_alias"],
    )


def finish_kelt_source(products, cache):
    source = products[-1]["archive_row"]["kelt_sourceid"]
    available = {row_key("kelt", p["archive_row"]): p for p in products}
    modes = {
        (p["archive_row"]["kelt_orientation"], p["archive_row"]["proc_type"])
        for p in products
    }
    # Four modes cover the release's raw/TFA products on both mount sides.
    # When deductions from the page alone are insufficient (including a cursor
    # crossing this source), retrieve the complete exact-source catalogue page.
    if len(modes) < 4:
        rows, exhausted, _, _ = native_page(
            "kelt", "kelt_sourceid=" + archive_literal(source), None, 32
        )
        if (
            not exhausted
            or not rows
            or not set(available).issubset({row_key("kelt", r) for r in rows})
        ):
            raise ValueError("Archive changed during exact-source recheck")
        for row in rows:
            key = row_key("kelt", row)
            if key not in available:
                available[key] = measure("kelt", row, Path(cache))[1]
    return combined_kelt(list(available.values()), cache)


def run_query(survey, predicate, cache, after, limit, *, join_kelt=False):
    rows, terminal, url, following = native_page(survey, predicate, after, limit)
    checkpoint = {"previous_cursor": after or None, "objects": [], "exhausted": False}
    result = {
        "survey": survey,
        "query_url": url,
        "started_utc": datetime.now(UTC).isoformat(),
        "software": {
            "astropy": astropy.__version__,
            "numpy": np.__version__,
            "worker_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "hypothesis_sha256": hashlib.sha256(
                Path(hypotheses.__file__).read_bytes()
            ).hexdigest(),
        },
        "checkpoint": checkpoint,
        "results": [],
        "blocked": None,
        "scope": "One reduction per native archive product. Coincident east/west or raw/TFA reductions require cross-matching. "
        "Multiple peaks and one residual pass are tested on later observing dates. Localized single/double dips have no inferred period. "
        "The bounded period and duration grids, window function, red noise and blends limit sensitivity. The thresholds are screening diagnostics without a calibrated false-alarm probability. "
        "Epochs use the declared native archive clock and must be converted before cross-instrument fitting.",
    }
    result["archive_doi"] = "10.26133/NEA8" if survey == "kelt" else "10.26133/NEA9"
    if survey == "kelt":
        result["manifest_url"] = KELT_MANIFEST
        result["time_reference"] = HOST + "/docs/API_kelt_columns.html"
        result["deployment_reference"] = (
            "https://astronomy.osu.edu/ISL/instruments/kelt"
        )
    else:
        result["time_reference"] = HOST + "/docs/SuperWASPProcessing.html"
        result["flag_reference"] = "https://doi.org/10.1051/0004-6361/201015655"
    products = []
    if join_kelt:
        result["joint_source_checks"] = []
    for index, row in enumerate(rows):
        try:
            receipt, science = measure(survey, row, Path(cache))
            if join_kelt:
                products.append(science)
                next_row = rows[index + 1] if index + 1 < len(rows) else following
                if (
                    next_row is None
                    or next_row["kelt_sourceid"] != row["kelt_sourceid"]
                ):
                    joint = finish_kelt_source(products, cache)
                    result["joint_source_checks"].append(joint)
                    joint_h = [
                        dict(h, evidence_scope="joint KELT source")
                        for h in followup_hypotheses(joint)
                    ]
                    if joint_h:
                        receipt["hypotheses"] = merge_hypotheses(
                            receipt.get("hypotheses", []), joint_h
                        )
                        receipt.update(
                            joint_samples=joint["samples"],
                            joint_products=joint["products"],
                        )
                    if joint["status"] == "lead" and receipt["status"] != "lead":
                        receipt.update(
                            status="lead",
                            detail="Joint KELT source passed the locked holdout across unique native epochs.",
                            analysis_scope="joint KELT source",
                            joint_samples=joint["samples"],
                            joint_products=joint["products"],
                        )
                        attach_peak(receipt, joint)
                    products = []
        except (
            OSError,
            EOFError,
            ValueError,
            RuntimeError,
            sqlite3.Error,
            tarfile.TarError,
        ) as error:
            result["blocked"] = {"key": row_key(survey, row), "error": str(error)}
            break
        checkpoint["objects"].append(receipt)
        result["results"].append(science)
    checkpoint["exhausted"] = terminal and result["blocked"] is None
    return result


def combined_kelt(products, cache):
    """Recheck one exact KELT source across orientations using one value per native time."""
    selected = {}
    calibration = {}
    provenance = []
    source_ids = {r["archive_row"]["kelt_sourceid"] for r in products}
    if len(source_ids) != 1:
        raise ValueError("A combined search requires one exact archive source ID")
    for product in sorted(products, key=lambda p: row_key("kelt", p["archive_row"])):
        row = product["archive_row"]
        url = product["data_url"]
        path = (
            Path(cache)
            / "light-curves"
            / (hashlib.sha256(url.encode()).hexdigest() + ".tbl")
        )
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != product["sha256"]:
                raise ValueError(
                    "KELT cached file differs from its measured native receipt"
                )
        header, data = parse_product(path, "kelt")
        if not matches(row, "kelt", url, header, data):
            raise ValueError(
                "KELT cached source failed the native product identity check"
            )
        group = row_key("kelt", row)
        calibration[group] = data
        provenance.append({"key": group, "sha256": product["sha256"], "data_url": url})
        # Times are in the same native clock within one field. Prefer the TFA
        # reduction, use valid raw-only exposures, then the lower reported error.
        for time, mag, error in data.T:
            if not (
                np.isfinite(time)
                and np.isfinite(mag)
                and np.isfinite(error)
                and error > 0
            ):
                continue
            score = (row["proc_type"] == "tfa", -error)
            old = selected.get(time)
            if old is None or score > old[0]:
                selected[time] = (score, mag, error, group)
    times = np.asarray(sorted(selected))
    values = [selected[t] for t in times]
    data = np.asarray([times, [v[1] for v in values], [v[2] for v in values]])
    groups = np.asarray([v[3] for v in values])
    row = dict(
        products[0]["archive_row"],
        kelt_orientation="combined east/west",
        proc_type="unique TFA-preferred",
    )
    result = screen("kelt", row, data, data_groups=groups, calibration=calibration)
    input_rows = sum(r["archive_rows"] for r in products)
    finite_rows = sum(
        int(np.sum(np.isfinite(d).all(axis=0) & (d[2] > 0)))
        for d in calibration.values()
    )
    result.update(
        source_id=row["kelt_sourceid"],
        products=provenance,
        input_rows=input_rows,
        invalid_input_rows=input_rows - finite_rows,
        duplicate_measurements_removed=finite_rows - len(times),
        tfa_selected=sum(int(v[0][0]) for v in values),
        raw_selected=sum(int(not v[0][0]) for v in values),
        scope="One timestamp per exposure across reductions and mount orientations. The last quarter of observing dates is held out jointly. Zero points use each product's discovery-window observations only. Raw-only exposures can retain points the TFA reduction removed.",
    )
    return result


def run_source(survey, source_id, cache, *, after=None, max_sources=10):
    where = ORDER[survey][0] + "=" + archive_literal(source_id)
    result = run_query(survey, where, cache, after, max_sources)
    if survey == "kelt":
        if after is None and result["checkpoint"]["exhausted"] and result["results"]:
            result["joint_source_check"] = combined_kelt(result["results"], cache)
        else:
            result["joint_source_check"] = {
                "status": "incomplete",
                "detail": "A joint recheck requires a complete exact-source page beginning at its first product.",
            }
    return result


def run_partition(dossier, cache, *, after=None, max_sources=10):
    target = dossier["target"]
    if target.get("kind") != "ground_partition":
        raise ValueError("Expected ground_partition dossier")
    part = target["partition"]
    survey = part["survey"]
    if part["table"] != TABLES[survey]:
        raise ValueError("Unexpected ground survey table")
    if after is None:
        after = (dossier.get("ground_progress") or {}).get("cursor")
    result = run_query(
        survey, part["predicate"], cache, after, max_sources, join_kelt=survey == "kelt"
    )
    result.update(
        target=target["id"],
        partition_key=part["partition_key"],
        inventory_version=part.get("inventory_version"),
    )
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--dossier", type=Path)
    group.add_argument(
        "--source-id",
        help="Screen the exact archive source ID, including its distinct native reductions.",
    )
    group.add_argument(
        "--cone", nargs=3, type=float, metavar=("RA", "DEC", "RADIUS_ARCSEC")
    )
    p.add_argument("--survey", choices=TABLES)
    p.add_argument("--after")
    p.add_argument("--max-sources", type=int, default=10)
    p.add_argument("--cache", type=Path, default=Path(".ground-cache"))
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    if args.dossier:
        dossier = json.loads(args.dossier.read_text())
        result = run_partition(
            dossier,
            args.cache,
            after=args.after or (dossier.get("ground_progress") or {}).get("cursor"),
            max_sources=args.max_sources,
        )
    else:
        if not args.survey:
            p.error("--survey is required for a source ID or cone")
        if args.source_id:
            result = run_source(
                args.survey,
                args.source_id,
                args.cache,
                after=args.after,
                max_sources=args.max_sources,
            )
        else:
            ra, dec, radius = args.cone
            if not (0 <= ra < 360 and -90 <= dec <= 90 and 0 < radius <= 3600):
                p.error("Use 0≤RA<360, −90≤Dec≤90, and 0<radius≤3600 arcsec.")
            where = f"1=CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',{ra},{dec},{radius / 3600}))"
            result = run_query(
                args.survey, where, args.cache, args.after, args.max_sources
            )
    content = json.dumps(result, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(content)
    else:
        print(content, end="")
    if result["blocked"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
