#!/usr/bin/env python3
"""Targeted ESO, CARMENES, DACE and NASA/UKIRT observation inventory.

Run with --ra, --dec and --name. Use --rv-instrument for an optional independent
DACE velocity screen. The evidence keeps raw frames, archive metadata and measured
time series distinct. Archive searches can return neighbours or multiple reductions.
"""

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import tarfile
import tempfile
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

ESO = "https://archive.eso.org/tap_obs/sync"
GAVO = "https://dc.g-vo.org/tap/sync"
NASA = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
DACE = "https://spectroscopy-webapp-pg.obsuksprd2.unige.ch/target/"
UKIRT = "https://exoplanetarchive.ipac.caltech.edu/data/ETSS/UKIRT/metadata/"
MAX_BYTES = 48 * 1024**2


def finite(v):
    try:
        n = float(v)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def quote_sql(v):
    return "'" + str(v).replace("'", "''") + "'"


def tap_url(endpoint, query):
    return (
        endpoint
        + "?"
        + urlencode(
            {"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": query}
        )
    )


def read_bytes(url, accept, cache):
    key = hashlib.sha256((accept + "\n" + url).encode()).hexdigest()
    cached = Path(cache) / (key + ".body") if cache else None
    if (
        cached
        and cached.is_file()
        and time.time() - cached.stat().st_mtime < 86400
        and cached.stat().st_size <= MAX_BYTES
    ):
        return cached.read_bytes(), datetime.fromtimestamp(
            cached.stat().st_mtime, UTC
        ).isoformat()
    req = Request(
        url,
        headers={
            "Accept": accept,
            "User-Agent": "Open-Exoplanet-Agents/specialist-archives",
        },
    )
    with urlopen(req, timeout=45) as response:
        payload = response.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise ValueError("Archive response exceeded 48 MiB; inventory is incomplete")
    if cached:
        cached.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cached.parent, delete=False) as tmp:
            tmp.write(payload)
        os.replace(tmp.name, cached)
    return payload, datetime.now(UTC).isoformat()


def get(source, url, accept, cache):
    source["queries"].append(url)
    payload, when = read_bytes(url, accept, cache)
    source["responses"].append(
        {
            "url": url,
            "sha256": hashlib.sha256(payload).hexdigest(),
            "bytes": len(payload),
            "retrieved_utc": when,
        }
    )
    return payload


def csv_rows(payload, required):
    table = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))
    if not set(required) <= set(table.fieldnames or []):
        raise ValueError("Unexpected archive CSV columns")
    return list(table)


def separation(ra, dec, a, d):
    a, d = finite(a), finite(d)
    if a is None or d is None or not (-90 <= d <= 90):
        return None
    ra, dec, a, d = map(math.radians, (ra, dec, a, d))
    half = (
        math.sin((dec - d) / 2) ** 2
        + math.cos(dec) * math.cos(d) * math.sin((ra - a) / 2) ** 2
    )
    return 7200 * math.degrees(math.asin(min(1, math.sqrt(max(0, half)))))


def rectangle(ra, dec, radius, racol, deccol):
    # ESO dbo.raw includes some nonphysical historical coordinates. A scalar
    # box plus a local spherical cut avoids constructing invalid SQL geometry.
    r = radius / 3600
    low, high = max(-90, dec - r), min(90, dec + r)
    expr = f"{deccol} BETWEEN {low:.10f} AND {high:.10f}"
    if max(abs(low), abs(high)) >= 90:
        return expr
    w = math.degrees(
        math.asin(min(1, math.sin(math.radians(r)) / math.cos(math.radians(dec))))
    )
    a, b = (ra - w) % 360, (ra + w) % 360
    lon = (
        f"{racol} BETWEEN {a:.10f} AND {b:.10f}"
        if a <= b
        else f"({racol}>={a:.10f} OR {racol}<={b:.10f})"
    )
    return expr + " AND " + lon


def tap_pages(source, cache, endpoint, table, columns, where, key, limit):
    cursor = None
    sent = 0
    while True:
        count = min(512, limit - sent + 1) if limit is not None else 512
        suffix = "" if cursor is None else " AND " + key + ">" + quote_sql(cursor)
        sql = f"SELECT TOP {count} {','.join(columns)} FROM {table} WHERE {where}{suffix} ORDER BY {key}"
        url = tap_url(endpoint, sql)
        rows = csv_rows(get(source, url, "text/csv", cache), columns)
        for r in rows:
            if limit is not None and sent >= limit:
                source.update(status="partial", truncated=True, resume_after=cursor)
                return
            if not r[key] or r[key] == cursor:
                raise ValueError("Archive cursor failed to advance")
            cursor = r[key]
            sent += 1
            yield r, url
        if len(rows) < count:
            return


def observation(
    source, collection, title, kind, identifier, product, url, level, **values
):
    return dict(
        source=source["name"],
        collection=collection,
        title=title,
        kind=kind,
        obs_id=identifier,
        access_url=product,
        url=url,
        data_level=level,
        **values,
    )


def eso_kind(instrument, technique, generic):
    text = (instrument + " " + technique).upper()
    if re.search(r"GRAVITY|MATISSE|PIONIER|AMBER|MIDI|INTERFER", text):
        return "interferometry"
    if re.search(r"SPHERE|CORONAGR|NAOS\+CONICA|NACO", text):
        return (
            "high_contrast_imaging"
            if "CORON" in text or "SPHERE" in text
            else "imaging"
        )
    if re.search(r"SPECTR|ECHELLE|HARPS|ESPRESSO|UVES|XSHOOTER|CRIRES", text):
        return "spectroscopy"
    if "IMAGE" in text or "IMAGING" in text:
        return "imaging"
    return generic


def eso(source, t, cache, limit, out):
    ra, dec = t["ra"], t["dec"]
    where = rectangle(ra, dec, 30, "ra", "dec")
    end = datetime.now(UTC).strftime("%Y-%m-%d")
    columns = [
        "dp_id",
        "instrument",
        "target",
        "dp_tech",
        "dp_type",
        "ra",
        "dec",
        "mjd_obs",
        "access_url",
        "datalink_url",
        "release_date",
    ]
    for r, url in tap_pages(
        source,
        cache,
        ESO,
        "dbo.raw",
        columns,
        f"dp_cat='SCIENCE' AND release_date<'{end}' AND {where}",
        "dp_id",
        limit,
    ):
        sep = separation(ra, dec, r["ra"], r["dec"])
        if sep is None or sep > 30:
            continue
        product = r["access_url"] or None
        out.append(
            observation(
                source,
                r["instrument"],
                r["target"] + " · " + r["dp_id"],
                eso_kind(r["instrument"], r["dp_tech"], "raw_observation"),
                r["dp_id"],
                product,
                url,
                "raw",
                publisher_did="ivo://eso.org/ID?" + r["dp_id"],
                ra_deg=finite(r["ra"]),
                dec_deg=finite(r["dec"]),
                separation_arcsec=sep,
                association="telescope pointing within 30 arcsec; identify the source on the frame",
                start_mjd=finite(r["mjd_obs"]),
                technique=r["dp_tech"],
                product_type=r["dp_type"],
                datalink_url=r["datalink_url"] or None,
                access_format="FITS",
                analysis_status="requires instrument calibration and host localization",
            )
        )


def processed_eso(source, t, cache, limit, out):
    # Restrict this targeted adapter to high-contrast and optical interferometry.
    cols = [
        "obs_publisher_did",
        "obs_id",
        "instrument_name",
        "obs_collection",
        "target_name",
        "dataproduct_type",
        "calib_level",
        "s_ra",
        "s_dec",
        "t_min",
        "t_max",
        "access_url",
        "access_format",
    ]
    region = rectangle(t["ra"], t["dec"], 30, "s_ra", "s_dec")
    instruments = (
        "('SPHERE','GRAVITY','MATISSE','PIONIER','AMBER','MIDI','NACO','NAOS+CONICA')"
    )
    where = f"instrument_name IN {instruments} AND obs_release_date<'{datetime.now(UTC):%Y-%m-%d}' AND {region}"
    for r, url in tap_pages(
        source, cache, ESO, "ivoa.obscore", cols, where, "obs_publisher_did", limit
    ):
        sep = separation(t["ra"], t["dec"], r["s_ra"], r["s_dec"])
        if sep is None or sep > 30:
            continue
        out.append(
            observation(
                source,
                r["obs_collection"],
                r["target_name"] + " · " + r["obs_id"],
                eso_kind(r["instrument_name"], r["dataproduct_type"], "imaging"),
                r["obs_id"],
                r["access_url"] or None,
                url,
                "calibrated_product" if int(r["calib_level"] or 0) >= 2 else "raw",
                publisher_did=r["obs_publisher_did"],
                ra_deg=finite(r["s_ra"]),
                dec_deg=finite(r["s_dec"]),
                instrument=r["instrument_name"],
                start_mjd=finite(r["t_min"]),
                end_mjd=finite(r["t_max"]),
                association="product centre within 30 arcsec; validate the depicted target and observing mode",
                separation_arcsec=sep,
                access_format=r["access_format"],
                analysis_status="specialist reduction or model fitting required",
            )
        )


def carmenes_url(identifier):
    if not re.fullmatch(r"J[0-9]{5}[+-][0-9]{3}[A-Za-z]*", identifier):
        raise ValueError("Invalid CARMENES catalog identifier")
    return "https://carmenes.cab.inta-csic.es/gto/getDR1DataPublic.action?" + urlencode(
        {"id": identifier + "_SERVAL+RACOON.csv"}
    )


def carmenes(source, t, cache, limit, out):
    cols = ["carmenes_id", "name", "ra", "dec", "nobs"]
    where = rectangle(t["ra"], t["dec"], 12, "ra", "dec")
    first = len(out)
    for r, meta in tap_pages(
        source, cache, GAVO, "carmenes.objects", cols, where, "carmenes_id", limit
    ):
        sep = separation(t["ra"], t["dec"], r["ra"], r["dec"])
        if sep is None or sep > 12:
            continue
        identifier = r["carmenes_id"]
        url = tap_url(
            GAVO,
            "SELECT object,bjd,a_rv,err_a_rv,rv,err_rv,spec_flag,spec_accref,halpha,ccf_bis FROM carmenes.rvs WHERE object="
            + quote_sql(identifier)
            + " ORDER BY bjd",
        )
        advertised = (finite(r["nobs"]) or 0) > 0
        out.append(
            observation(
                source,
                "CARMENES DR1",
                r["name"] + " · " + identifier,
                "radial_velocity",
                identifier,
                carmenes_url(identifier) if advertised else None,
                meta,
                "measurements" if advertised else "metadata",
                archive_target=r["name"],
                secondary_measurement_url=url,
                ra_deg=finite(r["ra"]),
                dec_deg=finite(r["dec"]),
                separation_arcsec=sep,
                association="published DR1 coordinate within 12 arcsec; validate aliases and proper motion",
                access_format="CSV",
                unit_reference="https://carmenes.cab.inta-csic.es/gto/jsp/dr1Public.jsp",
                reported_observations=finite(r["nobs"]),
                citation="2023A&A...670A.139R",
                time_system="Published barycentric JD, time scale unverified",
                analysis_status="Publisher AVC and E_AVC in m/s. Use the originating release for velocity units and zero-point corrections.",
            )
        )

    for r in out[first:]:
        r["nearby_catalog_sources"] = (
            len(out) - first if source["status"] == "complete" else None
        )


def dace_url(name):
    return (
        DACE
        + quote(name, safe="")
        + "/timeseries/radial-velocities?"
        + urlencode(
            {"limit": "10000", "filters": '{"is_latest_drs":{"is":true}}', "sort": "{}"}
        )
    )


def dace_columns(payload):
    doc = json.loads(payload)
    if not isinstance(doc.get("parameters"), list):
        raise TypeError("DACE response has no parameter list")
    data, units = {}, {}
    for p in doc["parameters"]:
        key = p["variableName"]
        if key not in {
            "rv_id",
            "spectrum_id",
            "rjd",
            "rv",
            "rv_err",
            "instrument_name",
            "ins_mode",
            "ccf_mask",
            "status_public",
            "target_catname",
            "ra_deg",
            "dec_deg",
            "date_night",
            "rv_extraction_method",
            "source_product_file_ext",
            "version_major",
            "version_minor",
            "version_patch",
            "file_rootname",
            "drs_qc",
            "pub_bibcode",
            "pub_reference",
            "source_product_file_rootname",
        }:
            continue
        vals = next(
            (
                p[k]
                for k in (
                    "doubleValues",
                    "intValues",
                    "stringValues",
                    "boolValues",
                    "floatValues",
                )
                if k in p
            ),
            [],
        )
        occurrences = p.get("occurrences")
        if occurrences:
            if (
                len(occurrences) != len(vals)
                or min(occurrences) < 0
                or sum(occurrences) > 200000
            ):
                raise ValueError("Invalid DACE run lengths")
            vals = [
                value for value, count in zip(vals, occurrences) for _ in range(count)
            ]
        data[key] = vals
        units[key] = p.get("unit", "")
    if not data or not data.get("rv_id", []):
        return [], units
    n = len(data["rv_id"])
    required = {
        "rjd",
        "rv",
        "rv_err",
        "instrument_name",
        "status_public",
        "target_catname",
        "source_product_file_ext",
    }
    if not required <= data.keys() or any(len(v) != n for v in data.values()):
        raise ValueError(
            "DACE columns differ in length or required provenance is missing"
        )
    return [{k: v[i] for k, v in data.items()} for i in range(n)], units


def dace(source, t, cache, limit, out):
    name = t.get("name") or t.get("catalog_id")
    if not name:
        source.update(
            status="not applicable", reason="DACE requires a target identifier"
        )
        return
    url = dace_url(name)
    rows, units = dace_columns(get(source, url, "application/json", cache))
    if not rows:
        return
    public = [r for r in rows if r["status_public"] is True]
    if len(rows) >= 10000:
        source.update(status="partial", truncated=True)
    coordinates = [
        separation(t["ra"], t["dec"], r.get("ra_deg"), r.get("dec_deg")) for r in public
    ]
    admitted = [r for r, sep in zip(public, coordinates) if sep is None or sep <= 30]
    if not admitted:
        return
    if any(sep is not None and sep > 30 for sep in coordinates):
        source["position_mismatch_rows"] = sum(
            sep is not None and sep > 30 for sep in coordinates
        )
    names = sorted({r["target_catname"] for r in admitted})
    dates = sorted({r.get("date_night") for r in admitted if r.get("date_night")})
    out.append(
        observation(
            source,
            "DACE public spectroscopy",
            " / ".join(names) + " · public radial velocities",
            "radial_velocity",
            "dace:rv:" + ",".join(names),
            url,
            url,
            "measurements",
            access_format="DACE parameter JSON",
            http_accept="application/json",
            archive_names=names,
            archive_rows=len(admitted),
            instruments=dict(
                sorted(Counter(r["instrument_name"] for r in admitted).items())
            ),
            exposure_count_scope="Counts include archive reductions of the same exposures",
            observation_dates=[dates[0], dates[-1]] if dates else None,
            time_system="DACE barycentric reduced Julian days; absolute timescale unspecified",
            velocity_unit=units.get("rv"),
            association="DACE name resolution; missing exposure pointings require a host check",
            sha256=source["responses"][-1]["sha256"],
        )
    )


def ukirt(source, t, cache, limit, out):
    cols = [
        "sourceid",
        "phot_method",
        "obs_year",
        "bulge",
        "field",
        "ccdid",
        "hjdstart",
        "hjdstop",
        "hjd_ref",
        "ra",
        "dec",
        "npts",
        "ogle_id",
        "moa_id",
    ]
    where = rectangle(t["ra"], t["dec"], 3, "ra", "dec")
    # H and K measurements may share a source ID. Group all rows in a cone
    # before producing one logical source record that names its band members.
    bound = limit if limit is not None else 10000
    meta = tap_url(
        NASA,
        f"SELECT TOP {bound + 1} {','.join(cols)} FROM ukirttimeseries WHERE {where} ORDER BY sourceid,hjdstart,hjdstop",
    )
    raw = csv_rows(get(source, meta, "text/csv", cache), cols)
    if len(raw) > bound:
        source.update(status="partial", truncated=True)
    grouped = defaultdict(list)
    for row in raw[:bound]:
        grouped[row["sourceid"]].append(row)
    for related in grouped.values():
        r = related[0]
        sep = separation(t["ra"], t["dec"], r["ra"], r["dec"])
        if sep is None or sep > 3:
            continue
        # These names are published in NASA's per-year wget manifests. Files
        # inside the field/CCD TAR carry the source ID and the observing band.
        sid = r["sourceid"]
        y = int(r["obs_year"])
        prefix = f"CASU_{y % 100:02d}_"
        if y >= 2017:
            prefix += r["bulge"] + "_"
        folder = prefix + f"{int(r['field']):02d}_{int(r['ccdid'])}"
        known = (
            2015 <= y <= 2019
            and r["phot_method"].upper() == "CASU"
            and re.fullmatch(r"ukirt_c_\d{4}_[csn]_\d+_\d+_\d+", sid)
        )
        product = UKIRT + f"tar/{y}/{folder}.tar" if known else None
        record = observation(
            source,
            "UKIRT Microlensing Survey",
            sid,
            "microlensing_photometry",
            sid,
            product,
            meta,
            "measurements" if known else "metadata",
            ra_deg=finite(r["ra"]),
            dec_deg=finite(r["dec"]),
            separation_arcsec=sep,
            association="UKIRT source within 3 arcsec; confirm source identity in this crowded field",
            access_scope="shared field and detector TAR",
            archive_member_pattern=f"{folder}/{sid}_*_lc.tbl" if known else None,
            access_format="TAR containing IPAC ASCII photometry",
            reported_observations=sum(int(v["npts"] or 0) for v in related),
            catalogue_rows=len(related),
            hjd_start=min(
                (
                    float(v["hjdstart"]) + float(v["hjd_ref"])
                    for v in related
                    if v["hjdstart"] and v["hjd_ref"]
                ),
                default=None,
            ),
            hjd_end=max(
                (
                    float(v["hjdstop"]) + float(v["hjd_ref"])
                    for v in related
                    if v["hjdstop"] and v["hjd_ref"]
                ),
                default=None,
            ),
            citation="doi:10.26133/NEA7",
            ogle_id=r["ogle_id"] or None,
            moa_id=r["moa_id"] or None,
            analysis_status="Survey photometry; requires microlensing-model fitting",
        )
        out.append(record)
        if r["ogle_id"]:
            add_ogle(out, r["ogle_id"], meta, "UKIRT catalogue cross-identification")


def read_ukirt_source(raw, max_bytes=16 * 1024**2):
    """Inspect the requested member in an official bulk TAR without materializing the field."""
    sid = raw["obs_id"]
    url = raw["access_url"]
    if not (
        isinstance(url, str)
        and url.startswith(UKIRT + "tar/")
        and re.fullmatch(r"ukirt_c_\d{4}_[nsc]_\d+_\d+_\d+", sid)
    ):
        raise ValueError("Expected a NASA UKIRT source and official field container")
    if not 512 <= max_bytes <= 2**31:
        raise ValueError(
            "Choose an explicit UKIRT scan budget between 512 bytes and 2 GiB"
        )
    folder = url.rsplit("/", 1)[-1].removesuffix(".tar")
    names = {f"{folder}/{sid}_{band}_lc.tbl": band.upper() for band in ("h", "k")}
    req = Request(
        url,
        headers={
            "Range": f"bytes=0-{max_bytes - 1}",
            "User-Agent": "Open-Exoplanet-Agents/UKIRT",
        },
    )
    results = []
    scanned = 0
    total = None
    ended = False
    with urlopen(req, timeout=120) as response:
        range_head = re.fullmatch(
            r"bytes 0-\d+/(\d+)", response.headers.get("Content-Range", "")
        )
        if range_head:
            total = int(range_head[1])
        elif response.headers.get("Content-Length", "").isdigit():
            total = int(response.headers["Content-Length"])

        class LimitedReader:
            def read(self, count):
                nonlocal scanned
                block = (
                    response.read(min(count, max_bytes - scanned))
                    if scanned < max_bytes
                    else b""
                )
                scanned += len(block)
                return block

        try:
            with tarfile.open(fileobj=LimitedReader(), mode="r|") as archive:
                for member in archive:
                    if not member.isfile() or member.name not in names:
                        continue
                    if member.size > 8 * 1024**2:
                        raise ValueError("Unexpected single-star table size")
                    content = archive.extractfile(member).read()
                    lines = content.decode("ascii").splitlines()
                    meta = {
                        m[1].lower(): m[2].strip(" '")
                        for line in lines
                        if (m := re.fullmatch(r"\\(\w+)\s*=\s*(.+)", line))
                    }
                    band = names[member.name]
                    if (
                        meta.get("lcid") != sid
                        or meta.get("filter") != band
                        or not any("hjd = HJD-2450000" in line for line in lines)
                    ):
                        raise ValueError(
                            "Target ID, band or time axis in UKIRT member differs from archive metadata"
                        )
                    values = []
                    for line in lines:
                        fields = line.split()
                        if len(fields) != 3:
                            continue
                        t, mag, error = map(finite, fields)
                        if (
                            t is not None
                            and mag is not None
                            and error is not None
                            and error > 0
                        ):
                            values.append([t + 2450000, mag, error])
                    results.append(
                        {
                            "member": member.name,
                            "sha256": hashlib.sha256(content).hexdigest(),
                            "band": band,
                            "columns": ["hjd", "magnitude", "error_magnitude"],
                            "measurements": values,
                            "valid_epochs": len(values),
                        }
                    )
                    if int(sid.split("_")[2]) < 2017 or len(results) == 2:
                        break
                else:
                    ended = True
        except tarfile.ReadError:
            if scanned < max_bytes:
                raise
    return {
        "source_id": sid,
        "archive_url": url,
        "scan_budget_bytes": max_bytes,
        "bytes_read": scanned,
        "archive_bytes": total,
        "complete_archive_scan": ended and total is not None and total <= max_bytes,
        "curves": results,
        "status": "measured photometry"
        if results
        else "source member not reached within scan budget",
        "interpretation": "UKIRT source brightness in original band and heliocentric dates. A microlensing planet requires an independently vetted event model.",
    }


def add_ogle(out, name, metadata_url, association):
    m = re.fullmatch(
        r"(?:OGLE[- ])?(\d{4})-(BLG)-(\d{4,5})", str(name).strip(), re.IGNORECASE
    )
    if not m:
        return
    year, _region, number = m.groups()
    base = f"https://www.astrouw.edu.pl/ogle/ogle4/ews/{year}/blg-{number}"
    if int(year) < 2011:
        return
    out.append(
        {
            "source": "OGLE EWS",
            "collection": "OGLE-IV published alerts",
            "title": f"OGLE-{year}-BLG-{number}",
            "kind": "microlensing_photometry",
            "obs_id": f"OGLE-{year}-BLG-{number}",
            "data_level": "measurements",
            "access_url": base + "/phot.dat",
            "url": f"https://ogle.astrouw.edu.pl/ogle4/ews/{year}/blg-{number}.html",
            "discovery_query": metadata_url,
            "access_format": "ASCII epoch photometry",
            "association": association,
            "analysis_status": "Verify event field and passband. Planetary interpretation requires microlensing-model fitting.",
        }
    )


def named_ogle(source, t, cache, limit, out):
    m = re.fullmatch(
        r"(?:OGLE[- ])?(\d{4})-BLG-(\d{4,5})",
        str(t.get("name", "")).strip(),
        re.IGNORECASE,
    )
    if not m or int(m[1]) < 2011:
        source.update(
            status="not applicable",
            reason="Needs an OGLE-IV alert ID or a UKIRT cross-identification",
        )
        return
    url = f"https://ogle.astrouw.edu.pl/ogle4/ews/{m[1]}/blg-{m[2]}.html"
    page = get(source, url, "text/html", cache).decode("latin1")
    if ("OGLE-" + m[1] + "-BLG-" + m[2]) not in page.upper() or "/phot.dat" not in page:
        raise ValueError(
            "OGLE page lacks the expected event identity or measurement link"
        )
    add_ogle(out, t["name"], url, "exact published event identifier")


PROVIDERS = {
    "ESO public raw": eso,
    "ESO reduced imaging and interferometry": processed_eso,
    "CARMENES DR1": carmenes,
    "DACE spectroscopy": dace,
    "NASA UKIRT": ukirt,
    "OGLE EWS": named_ogle,
}


def identity(row):
    if row.get("publisher_did"):
        return row["publisher_did"]
    if row.get("access_scope") == "shared field and detector TAR":
        return "UKIRT:" + row["obs_id"]
    return row.get("access_url") or (row["source"] + ":" + row["obs_id"])


def gather_observations(target, cache, *, providers=None, limit=None):
    """Inventory per provider. Optional positive limit bounds TAP rows, and marks truncation."""
    t = dict(target.get("target", target))
    for key in ("ra", "dec"):
        t[key] = finite(t.get(key, t.get(key + "_deg")))
    if (
        t["ra"] is None
        or t["dec"] is None
        or not (0 <= t["ra"] < 360 and -90 <= t["dec"] <= 90)
    ):
        raise ValueError("Valid target ICRS ra and dec in degrees required")
    if limit is not None and limit < 1:
        raise ValueError("Positive row limit required")
    choices = list(PROVIDERS) if providers is None else list(providers)
    if any(k not in PROVIDERS for k in choices):
        raise ValueError("Unknown specialist provider")

    def run(name):
        entry = {
            "name": name,
            "status": "complete",
            "queries": [],
            "responses": [],
            "rows": 0,
        }
        observations = []
        try:
            PROVIDERS[name](entry, t, cache, limit, observations)
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            entry.update(
                status="partial" if observations else "unavailable",
                error=str(exc)[:350],
            )
        entry["rows"] = len(observations)
        return entry, observations

    sources, records = [], {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for source, observations in pool.map(run, choices):
            sources.append(source)
            for r in observations:
                records.setdefault(identity(r), r)
    status = (
        "partial"
        if any(s["status"] in ("partial", "unavailable") for s in sources)
        else "complete"
    )
    return {
        "status": status,
        "scope": "Only selected public providers, their named releases and angular match windows",
        "sources": sources,
        "observations": list(records.values()),
    }


def normalized_name(name):
    return re.sub(
        r"[^a-z0-9]+", "", unicodedata.normalize("NFKD", str(name or "")).casefold()
    )


def target_names(target):
    names = [target.get(k) for k in ("catalog_id", "id", "name")]
    for item in target.get("verified_aliases", []):
        names.append(
            item
            if isinstance(item, str)
            else item.get("name")
            if isinstance(item, dict)
            else None
        )
    return {normalized_name(n) for n in names if n}


def common_fit(epochs, velocities, errors, instrument, known_periods, relative=False):
    import numpy as np

    try:
        from search_rv import analyse
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "rv-discovery"))
        from search_rv import analyse
    if len(epochs) < 32:
        raise ValueError(
            "Fewer than 32 usable independent exposures for a chronological screen"
        )
    fit = analyse(
        np.array(epochs, float),
        np.array(velocities, float),
        np.array(errors, float),
        np.full(len(epochs), instrument),
        [
            {"period_days": float(p), "basis": "harmonic", "harmonics": 2}
            for p in known_periods
        ],
    )
    if relative:
        # Preserve the source's reduced axis. Period and velocity do not require
        # an assumed absolute offset or an undocumented time-standard conversion.
        for section in ("training", "held_out", "observing_history"):
            fit[section] = {
                k.replace("_bjd", "_rjd"): v for k, v in fit[section].items()
            }
    return fit


def report_group(base, label, rows, verified, description, known, relative):
    unique = {}
    for time_val, velocity, error, exposure in rows:
        if exposure not in unique:
            unique[exposure] = (time_val, velocity, error)
    series = sorted(unique.values())
    result = dict(
        base,
        instrument=label,
        rows_used=len(series),
        identity_verified=bool(verified),
        identity_description=description,
        known_periods_days=list(known),
        interpretation="Unvetted residual search. Alternative publications and reductions can share exposures.",
    )
    if not verified:
        result.update(
            status="ambiguous", reason="Verify the source association before fitting"
        )
    elif not series:
        result.update(
            status="insufficient",
            reason="No public, eligible and attributable velocities in this group",
        )
    else:
        times, vel, err = zip(*series)
        prefix = "rjd" if relative else "bjd"
        result["first_" + prefix] = times[0]
        result["last_" + prefix] = times[-1]
        try:
            result.update(
                status="screened",
                fit=common_fit(times, vel, err, label, known, relative),
            )
        except (ValueError, ArithmeticError) as exc:
            result.update(status="insufficient", reason=str(exc))
    return result


def screen_dace(raw, target, cache, known):
    url = raw["access_url"]
    if (
        not isinstance(url, str)
        or not url.startswith(DACE)
        or not urlsplit(url).path.endswith("/timeseries/radial-velocities")
    ):
        raise ValueError("DACE series requires its official per-target product")
    payload, when = read_bytes(url, "application/json", cache)
    digest = hashlib.sha256(payload).hexdigest()
    if raw.get("sha256") and digest != raw["sha256"]:
        raise ValueError("DACE inventory and measurement digests differ")
    rows, units = dace_columns(payload)
    if (
        units.get("rjd") != "RJD"
        or units.get("rv") != "MPS"
        or units.get("rv_err") != "MPS"
    ):
        raise ValueError("Unrecognized DACE time or velocity units")
    base = {
        "target": target.get("catalog_id") or target.get("name"),
        "data_url": url,
        "source_sha256": digest,
        "retrieved_utc": when,
        "velocity_unit": "m/s",
        "time_scale": "DACE archive barycentric RJD, days; absolute reference and timescale left unspecified",
    }
    names = target_names(target)
    ra, dec = finite(target.get("ra")), finite(target.get("dec"))
    groups = defaultdict(list)
    reasons = defaultdict(Counter)
    verified = defaultdict(bool)
    for r in rows:
        if not r["status_public"]:
            continue
        inst = str(r["instrument_name"] or "unknown instrument")
        pub = (
            r.get("source_product_file_ext") == "PUB"
            and r.get("rv_extraction_method") == "PUB"
        )
        if pub:
            ref = r.get("pub_bibcode") or r.get("pub_reference")
            label = inst + " / publication " + str(ref or "(unidentified)")
        else:
            version = ".".join(
                str(r.get(k, ""))
                for k in ("version_major", "version_minor", "version_patch")
            )
            label = " / ".join(
                [
                    inst,
                    str(r.get("ins_mode") or "unspecified mode"),
                    str(r.get("ccf_mask") or "unspecified mask"),
                    "DRS " + version,
                ]
            )
        dest = groups[label]
        source_name = normalized_name(r.get("target_catname"))
        same = source_name in names
        sep = (
            separation(ra, dec, r.get("ra_deg"), r.get("dec_deg"))
            if ra is not None and dec is not None
            else None
        )
        if not same or (sep is not None and sep > 30):
            reasons[label]["source identifier or exposure position mismatch"] += 1
            continue
        verified[label] = True
        t, v, e = map(finite, (r["rjd"], r["rv"], r["rv_err"]))
        if t is None or v is None or e is None or e <= 0:
            reasons[label]["invalid measurement"] += 1
            continue
        if pub:
            if not ref:
                reasons[label]["missing publication identity"] += 1
                continue
            # A source table can share one filename for an entire observation
            # campaign. Its distinct published timestamps identify the samples.
            exposure = str(ref) + "/" + str(t)
        else:
            if (
                r.get("drs_qc") is not True
                or r.get("source_product_file_ext") != "POSTDRS_A"
                or r.get("rv_extraction_method") != "CCF"
            ):
                reasons[label]["quality failure or alternative extraction"] += 1
                continue
            exposure = r.get("file_rootname") or r.get("spectrum_id")
            if not exposure:
                reasons[label]["unidentified raw exposure"] += 1
                continue
        dest.append((t, v, e, exposure))
    results = []
    for label, measurements in sorted(groups.items()):
        item = report_group(
            base,
            label,
            measurements,
            verified[label],
            "Returned DACE target identifier matches the assignment or a verified alias; contradictory exposure positions excluded."
            if verified[label]
            else "DACE target identifier or exposure pointing could not be matched.",
            known,
            True,
        )
        item["exclusions"] = dict(reasons[label])
        results.append(item)
    return results


def screen_carmenes(raw, target, cache, known):
    star = raw["obs_id"]
    url = carmenes_url(star)
    if url != raw["access_url"]:
        raise ValueError("CARMENES primary URL and star identifier differ")
    names = target_names(target)
    sep = separation(
        float(target["ra"]), float(target["dec"]), raw.get("ra_deg"), raw.get("dec_deg")
    )
    matched = bool(
        {normalized_name(star), normalized_name(raw.get("archive_target"))} & names
    )
    # This is a star catalogue coordinate, distinct from a telescope pointing.
    positional = sep is not None and sep <= 1 and raw.get("nearby_catalog_sources") == 1
    verified = (matched and (sep is None or sep <= 12)) or positional
    detail = (
        "Matched published CARMENES star identifier"
        if matched
        else "Only CARMENES catalogue star in the 12-arcsec cone, within one arcsecond"
        if positional
        else "No exact CARMENES identifier or isolated subarcsecond catalogue association"
    )
    payload, when = read_bytes(url, "text/csv", cache)
    rows = csv_rows(payload, ["BJD", "AVC", "E_AVC", "FLAG", "TIMEID"])
    measured = []
    reasons = Counter()
    for row in rows:
        t, v, e = map(finite, (row["BJD"], row["AVC"], row["E_AVC"]))
        if finite(row["FLAG"]) != 0:
            reasons["nonzero or missing spectral quality flag"] += 1
            continue
        if (
            not row["TIMEID"]
            or t is None
            or v is None
            or e is None
            or e <= 0
            or not 2400000 < t < 2500000
        ):
            reasons["invalid time, uncertainty, velocity or exposure identity"] += 1
            continue
        measured.append((t, v, e, row["TIMEID"]))
    base = {
        "target": star,
        "data_url": url,
        "source_sha256": hashlib.sha256(payload).hexdigest(),
        "retrieved_utc": when,
        "velocity_unit": "m/s",
        "time_scale": "Original BJD in days; exact timescale unspecified",
        "calibration": "SERVAL nightly-zero-point corrected AVC and E_AVC; quality flag zero",
        "unit_reference": "https://carmenes.cab.inta-csic.es/gto/jsp/dr1Public.jsp",
    }
    result = report_group(
        base, "CARMENES VIS / SERVAL DR1", measured, verified, detail, known, False
    )
    result["exclusions"] = dict(reasons)
    return [result]


def screen_available_velocities(raw, target, cache, known_periods=()):
    """Return every supported homogeneous series, including ambiguous and insufficient results."""
    selected = {"DACE spectroscopy": screen_dace, "CARMENES DR1": screen_carmenes}.get(
        raw.get("source")
    )
    if selected is None or raw.get("kind") != "radial_velocity":
        return []
    if any(finite(k) is None or float(k) <= 0 for k in known_periods):
        raise ValueError("Known periods must be finite positive days")
    try:
        return selected(raw, target.get("target", target), cache, known_periods)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [
            {
                "status": "insufficient",
                "data_url": raw.get("access_url"),
                "source_sha256": None,
                "instrument": raw.get("collection"),
                "rows_used": 0,
                "identity_verified": False,
                "identity_description": "Published bytes or required metadata unavailable",
                "reason": str(exc)[:500],
            }
        ]


def analyze_dace(target, instrument, cache, known_periods=()):
    raw = {
        "source": "DACE spectroscopy",
        "kind": "radial_velocity",
        "access_url": dace_url(target),
    }
    groups = screen_available_velocities(raw, {"name": target}, cache, known_periods)
    matches = [r for r in groups if str(r["instrument"]).split(" / ")[0] == instrument]
    if not matches:
        return {
            "status": "insufficient",
            "instrument": instrument,
            "reason": "No supported DACE group for this instrument",
        }
    return next((r for r in matches if r["status"] == "screened"), matches[0])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--name", required=True)
    p.add_argument("--ra", required=True, type=float)
    p.add_argument("--dec", required=True, type=float)
    p.add_argument("--cache", type=Path, default=Path("archive-cache") / "specialist")
    p.add_argument("--provider", action="append", choices=list(PROVIDERS))
    p.add_argument("--limit", type=int)
    p.add_argument(
        "--rv-instrument",
        help="Exact DACE instrument from its inventory; optional numerical screen",
    )
    p.add_argument(
        "--ukirt-source",
        help="Exact UKIRT source ID whose actual H/K-band members to extract",
    )
    p.add_argument(
        "--ukirt-scan-mib",
        type=int,
        default=16,
        help="Maximum bytes to scan in a UKIRT field TAR; missing members remain explicitly partial",
    )
    p.add_argument("--known-period", type=float, action="append", default=[])
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    result = gather_observations(
        vars(args), args.cache, providers=args.provider, limit=args.limit
    )
    if args.ukirt_source:
        raw = next(
            (
                o
                for o in result["observations"]
                if o["source"] == "NASA UKIRT" and o["obs_id"] == args.ukirt_source
            ),
            None,
        )
        if raw is None:
            p.error("The specified UKIRT source was not found at these coordinates")
        result["microlensing_photometry"] = read_ukirt_source(
            raw, args.ukirt_scan_mib * 1024**2
        )
    if args.rv_instrument:
        result["radial_velocity_analysis"] = analyze_dace(
            args.name, args.rv_instrument, args.cache, args.known_period
        )
    data = json.dumps(result, allow_nan=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(data)
    else:
        print(data, end="")
