"""Read usable exposures from verified public light-curve products."""

import hashlib
import math
import os
import re
from datetime import UTC
from pathlib import Path
from urllib import parse, request
from uuid import uuid4

import numpy as np
import search as transit
from astropy.io import fits

MISSION = {"CoRoT": "CoRoT", "TIC": "TESS", "KIC": "Kepler", "EPIC": "K2"}
META = {"TESS": "sector", "Kepler": "quarter", "K2": "campaign"}
DAY_OFFSETS = {"bjd_tdb": 0.0, "bjdtdb": 0.0, "btjd": 2457000.0, "bkjd": 2454833.0}
ALLOWED_HOSTS = {
    "vizier.cfa.harvard.edu",
    "archive.stsci.edu",
    "irsa.ipac.caltech.edu",
    "mast.stsci.edu",
    "stpubdata.s3.amazonaws.com",
    "stpubdata.s3.us-east-1.amazonaws.com",
}


def archive_url(value):
    if not isinstance(value, str):
        raise TypeError("An archive product needs its source URL or MAST URI.")
    if value.startswith("mast:"):
        if not re.fullmatch(r"mast:[A-Za-z0-9_./+-]+", value) or ".." in value.split(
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
        raise ValueError("Unsupported public science archive URL.")
    if u.hostname == "vizier.cfa.harvard.edu":
        from corot_archive import BASE, FILE

        canonical = parse.urlunsplit(("https", u.netloc, u.path, u.query, ""))
        if not canonical.startswith(BASE) or not FILE.fullmatch(canonical[len(BASE) :]):
            raise ValueError("Expected an original CDS CoRoT science product")
    return parse.urlunsplit(("https", u.netloc, u.path, u.query, ""))


def target_identifier(target):
    if str(target.get("mission", "")).lower() == "corot":
        from corot_archive import identifier

        host = identifier(target)
        if host is not None:
            return f"CoRoT {host}"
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


def download(product, cache, byte_limit, offline):
    url = product["url"]
    if offline and product.get("path"):
        path = Path(product["path"])
        if not path.is_file():
            raise ValueError(f"Product file does not exist: {path}")
        if byte_limit is not None and path.stat().st_size > byte_limit:
            raise ValueError("Product exceeds configured download budget.")
        return path
    if offline:
        raise ValueError(
            "Local-only analysis needs a path and public URL for every product."
        )
    key = hashlib.sha256(url.encode()).hexdigest()[:20]
    filename = product.get("filename") or product_filename(url)
    if not re.fullmatch(r"[a-zA-Z0-9_.+-]{1,200}", filename):
        raise ValueError("Unexpected archive product filename.")
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / (key + "-" + filename)
    if path.is_file():
        if byte_limit is not None and path.stat().st_size > byte_limit:
            raise ValueError("Product exceeds configured download budget.")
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
                if byte_limit is not None and written > byte_limit:
                    raise ValueError("Product exceeds configured download budget.")
                dest.write(chunk)
        if product.get("format") != "ztf":
            with fits.open(tmp) as hdus:
                hdus.verify("exception")
        os.replace(tmp, path)
        return path
    finally:
        tmp.unlink(missing_ok=True)


def gather(target, override, indexed_only=False):
    """Union the pinned catalogue with live, independently reported archive lookups."""
    from datetime import datetime

    name = target_identifier(target)
    native_mission = MISSION[name.split()[0]]
    pinned = target.get("products") or target.get("observations") or []
    sources = []
    associations = []
    nearby = []
    statuses = []
    rows = []
    if override is not None:
        rows.extend(override)
        statuses.append("supplied")
    else:
        rows.extend(pinned)
        if (
            not pinned
            and target.get("data_url")
            and target.get("data_kind") != "product_index"
        ):
            rows.append({"url": target["data_url"], "segment": target.get("sector")})
        if not indexed_only:
            import archive_inventory
            import ground_archive

            if native_mission == "CoRoT":
                import corot_archive

                adapters = (corot_archive,)
            else:
                adapters = (archive_inventory, ground_archive)
            for adapter in adapters:
                try:
                    live = adapter.discover_products(target)
                except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                    live = {
                        "status": "unavailable",
                        "sources": [
                            {"archive": adapter.__name__, "error": str(exc)[:250]}
                        ],
                    }
                statuses.append(live["status"])
                sources.extend(live.get("sources", []))
                associations.append(
                    {
                        k: live[k]
                        for k in ("scope", "catalog_ids", "identity_evidence", "status")
                        if k in live
                    }
                )
                nearby.extend(live.get("nearby", []))
                rows.extend(live.get("products", []))
    products = {}
    invalid = []
    for row in rows:
        try:
            if isinstance(row, str):
                row = {"url": row}
            url = archive_url(row.get("url") or row.get("data_url") or row.get("uri"))
            filename = row.get("filename") or product_filename(url)
            if not re.fullmatch(r"[A-Za-z0-9_.+-]{1,200}", filename):
                raise ValueError("Unsupported archive filename")
            if row.get("format") != "ztf" and not filename.lower().endswith(
                (".fits", ".fits.gz")
            ):
                raise ValueError("Unsupported archive file type")
            mission = row.get("mission") or native_mission
            key = (mission, filename)
            # Merge the live identity and exposure metadata into pinned product rows.
            products[key] = {
                **products.get(key, {}),
                **row,
                "url": url,
                "mission": mission,
                "filename": filename,
                "expected_target": row.get("expected_target") or name,
            }
        except (KeyError, ValueError, TypeError) as exc:
            invalid.append({"reason": str(exc)[:200], "product": str(row)[:300]})

    def priority(p):
        fn = p["filename"].lower()
        # Alternate reductions of the same photons cannot be added. Keep the
        # shortest original integrations first so an FFI cannot displace 20-s data.
        cadence = p.get("cadence_seconds")
        if "fast-lc.fits" in fn:
            cadence = 20.0
        elif fn.startswith("tess") and fn.endswith("-s_lc.fits"):
            cadence = 120.0
        elif fn.startswith(("kplr", "ktwo")) and fn.endswith(
            ("_slc.fits", "_slc.fits.gz")
        ):
            cadence = 58.85
        elif fn.startswith(("kplr", "ktwo")) and fn.endswith(
            ("_llc.fits", "_llc.fits.gz")
        ):
            cadence = 1765.5
        elif not cadence and p.get("mission") == "TESS" and p.get("segment"):
            sector = int(p["segment"])
            cadence = 1800 if sector < 27 else 600 if sector < 56 else 200
        try:
            cadence = float(cadence)
        except (ValueError, TypeError):
            cadence = math.inf
        standard = str(p.get("pipeline", "")).upper() in {
            "SPOC",
            "KEPLER",
            "K2",
            "TESS-SPOC",
        } or fn.startswith(("tess20", "kplr", "ktwo"))
        return (cadence if cadence > 0 else math.inf, not standard, fn)

    return sorted(products.values(), key=priority), {
        "mode": "supplied_files"
        if override is not None
        else "indexed_only"
        if indexed_only
        else "live_and_indexed",
        "queried_utc": datetime.now(UTC).isoformat(),
        "pinned_products": len(pinned),
        "declared_segments": target.get("segment_count"),
        "status": statuses,
        "sources": sources,
        "archive_associations": associations,
        "nearby": nearby,
        "invalid": invalid,
        "live_queries_complete": bool(statuses)
        and all(s == "complete" for s in statuses),
    }


def occupied_intervals(t, width):
    """Union of accepted exposure intervals, preserving actual gaps in the sampling."""
    start, end = t - width / 2, t + width / 2
    cut = np.flatnonzero(start[1:] > end[:-1] + 1e-8) + 1
    return np.column_stack((start[np.r_[0, cut]], end[np.r_[cut, len(t)] - 1]))


def merge_intervals(old, new):
    if old is None or not len(old):
        return new
    value = np.vstack((old, new))
    value = value[np.argsort(value[:, 0])]
    ends = np.maximum.accumulate(value[:, 1])
    cut = np.flatnonzero(value[1:, 0] > ends[:-1] + 1e-8) + 1
    return np.column_stack((value[np.r_[0, cut], 0], ends[np.r_[cut, len(value)] - 1]))


def fresh_exposures(t, width, previous):
    if previous is None or not len(previous):
        return np.ones(len(t), dtype=bool)
    # A shared raw exposure in a different cadence or aperture must not vote twice.
    idx = np.searchsorted(previous[:, 1], t - width / 2 + 1e-8)
    return (idx == len(previous)) | (
        previous[np.minimum(idx, len(previous) - 1), 0] >= t + width / 2 - 1e-8
    )


def load_series(path, p, target):
    if p.get("format") == "corot":
        from corot_archive import read_product

        return read_product(path, p, target)
    if p.get("format") == "ztf":
        import ground_archive

        series, header = ground_archive.read_product(path, p, target)
        return series, header
    if p.get("reader_hint"):
        import archive_inventory

        return archive_inventory.read_product(path, p, target)
    with fits.open(path, memmap=False) as hdus:
        for table in hdus:
            if (
                not isinstance(table, fits.BinTableHDU)
                or "TIME" not in table.columns.names
            ):
                continue
            flux = next(
                (
                    c
                    for c in (
                        "PDCSAP_FLUX",
                        "KSPSAP_FLUX",
                        "DET_FLUX",
                        "CORR_FLUX",
                        "SAP_FLUX",
                        "FLUX",
                        "FCOR",
                    )
                    if c in table.columns.names
                ),
                None,
            )
            if flux:
                break
        else:
            raise ValueError("No supported linear time-series flux column.")
    return transit.fits_series(path, flux)


def prepare_history(target, products, known, args):
    parts, receipts, skipped = [], [], []
    remaining = None if args.max_mib is None else args.max_mib * 2**20
    occupied = {}
    for p in products:
        src = {
            k: p[k]
            for k in (
                "url",
                "filename",
                "mission",
                "pipeline",
                "band",
                "segment",
                "match_method",
                "expected_target",
                "native_run",
            )
            if p.get(k) is not None
        }
        try:
            if p.get("format") == "ztf" and args.products is None:
                import ground_archive

                path = ground_archive.download_product(p, args.cache, remaining)
            else:
                path = download(p, args.cache, remaining, args.products is not None)
            src["bytes"] = path.stat().st_size
            if remaining is not None:
                remaining -= src["bytes"]
            digest = transit.file_hash(path)
            if p.get("sha256") and p["sha256"].lower() != digest:
                raise ValueError("Archive product differs from the supplied SHA-256.")
            series, header = load_series(path, p, target)
            expected = p["expected_target"]
            if header.get("header_target") != expected:
                raise ValueError(
                    "Validated catalogue identity differs from the product header."
                )
            if p.get("retrieval"):
                src["retrieval"] = p["retrieval"]
            if p.get("data_url_used"):
                src["inventory_url"] = p["url"]
                src["url"] = p["data_url_used"]
            if header.get("archive_object_id"):
                src["archive_object_id"] = header["archive_object_id"]
            t, y, dy, reduction = transit.prepare(
                series,
                0 if p.get("format") == "ztf" else args.trend_days,
                minimum_rows=3 if series[2] is not None else 10,
            )
            seg = header.get(META.get(p["mission"], "segment"))
            if seg is None:
                seg = p.get("segment")
            if (
                p.get("format") != "ztf"
                and seg is not None
                and p.get("segment") is not None
                and int(seg) != int(p["segment"])
            ):
                raise ValueError("Archive segment differs from the observing metadata.")
            # Prefer per-file integration/cadence from actual headers. Never infer a
            # multi-night ground exposure from the interval between observing nights.
            for field in (
                "time_conversion",
                "flux_transform",
                "quality_rule",
                "exposure_duration_source",
                "header_separation_arcsec",
                "alternative_extensions",
                "contamination_fraction",
            ):
                if header.get(field) is not None:
                    src[field] = header[field]
            width = header.get("exposure_days")
            width_measured = width is not None and math.isfinite(width) and width > 0
            if width is None or not math.isfinite(width) or width <= 0:
                width = (
                    min(float(np.median(np.diff(t))), 1 / 24)
                    if p.get("format") != "ztf"
                    else 30 / 86400
                )
            instrument = (p["mission"], p.get("band") or "")
            old = occupied.get(instrument)
            fresh = fresh_exposures(t, width, old)
            src.update(
                sha256=digest,
                data_url=src["url"],
                header_target=expected,
                segment=seg,
                flux_column=header.get("flux_column"),
                exposure_days=width,
                exposure_width_source="file metadata"
                if width_measured
                else "estimated from cadence",
                start_bjd_tdb=float(t[0]),
                end_bjd_tdb=float(t[-1]),
                rows_read=reduction["rows_read"],
                rows_quality_selected=len(t),
                rows_duplicate=int((~fresh).sum()),
            )
            if not fresh.any():
                src.update(rows_used=0, coverage_role="overlapping_reduction")
                receipts.append(src)
                continue
            t, y, dy = t[fresh], y[fresh], dy[fresh]
            occupied[instrument] = merge_intervals(old, occupied_intervals(t, width))
            ok = np.ones(len(t), dtype=bool)
            for k in known:
                if k["maskable"]:
                    phase = (t - k["epoch_bjd_tdb"] + k["period_days"] / 2) % k[
                        "period_days"
                    ] - k["period_days"] / 2
                    ok &= np.abs(phase) > 0.75 * k["duration_hours"] / 24
            src.update(
                rows_used=int(ok.sum()),
                rows_known_masked=int((~ok).sum()),
                coverage_role="joint_input" if ok.any() else "catalog_mask_only",
            )
            receipts.append(src)
            if ok.any():
                parts.append({"t": t, "y": y, "dy": dy, "ok": ok, "source": src})
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            skipped.append({**src, "reason": str(exc)[:300]})
    parts.sort(key=lambda part: part["t"][0])
    windows = None
    for intervals in occupied.values():
        windows = merge_intervals(windows, intervals)
    observed_duration = (
        float((windows[:, 1] - windows[:, 0]).sum()) if windows is not None else 0.0
    )
    return parts, receipts, skipped, observed_duration
