"""Gaia DR3 solutions and epoch photometry, and NEOWISE single-exposure detections.

The Gaia source table verifies identity. Catalog membership creates no observation.
The WISE cone contains individual spacecraft detections that need association and
spacecraft timing before a joint BJD_TDB fit. Retain their archive provenance.
"""

import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.time import Time
from publications_inventory import Cache, Source
from specialist_archives import separation
from vo_timeseries import target_ids

GAIA = "https://gaia.aip.de/tap/sync"
DATALINK = "https://gaia.aip.de/datalink/links"
VIZ = "https://vizier.cfa.harvard.edu/viz-bin/votable"
WISE = "https://irsa.ipac.caltech.edu/cgi-bin/Gator/nph-query"
ASTROMETRY = (
    "parallax",
    "parallax_error",
    "pmra",
    "pmra_error",
    "pmdec",
    "pmdec_error",
    "ruwe",
    "astrometric_excess_noise",
    "astrometric_excess_noise_sig",
    "astrometric_params_solved",
    "visibility_periods_used",
)
GAIA_COLS = ",".join(
    (
        "source_id",
        "ra",
        "dec",
        "ref_epoch",
        *ASTROMETRY,
        "has_epoch_photometry",
        "non_single_star",
    )
)
WISE_COLS = "source_id,ra,dec,mjd,w1mpro,w1sigmpro,w2mpro,w2sigmpro,cc_flags,qual_frame,qi_fact,saa_sep,ph_qual,w1sat,w2sat"
NSS_TABLES = (
    "nss_two_body_orbit",
    "nss_acceleration_astro",
    "nss_non_linear_spectro",
    "nss_vim_fl",
)


def tap(sql):
    return (
        GAIA
        + "?"
        + urlencode(
            {"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "votable", "QUERY": sql}
        )
    )


def table(source, url, columns):
    raw, audit = source.get(url)
    if re.search(rb"<!\s*(DOCTYPE|ENTITY)", raw, re.IGNORECASE):
        raise ValueError("Unsupported XML external declaration")
    root = ET.fromstring(raw)
    if root.tag.rsplit("}", 1)[-1] != "VOTABLE":
        raise ValueError("Service returned a non-VOTable document")
    for info in root.findall(".//{*}INFO"):
        if (
            info.get("name", "").upper() == "QUERY_STATUS"
            and info.get("value", "").upper() != "OK"
        ):
            raise ValueError(
                "Archive reported "
                + str(info.get("value"))
                + ": "
                + (info.text or "")[:180]
            )
    required = set(columns.split(","))
    for t in root.findall(".//{*}TABLE"):
        names = [c.attrib["name"] for c in t.findall("{*}FIELD")]
        if not required.issubset(names):
            continue
        data = t.find("{*}DATA/{*}TABLEDATA")
        if data is None:
            raise ValueError("Incomplete or unsupported VOTable serialization")
        rows = []
        for record in data.findall("{*}TR"):
            values = [(c.text or "").strip() for c in record.findall("{*}TD")]
            if len(values) != len(names):
                raise ValueError("Incomplete science row")
            rows.append(dict(zip(names, values)))
        return rows, audit
    raise ValueError("Archive response lacks the requested table schema")


def numeric(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def position_at(ra, dec, pmra, pmdec, epoch, new_epoch):
    if any(numeric(x) is None for x in (ra, dec, pmra, pmdec, epoch)):
        return float(ra), float(dec)
    c = SkyCoord(float(ra) * u.deg, float(dec) * u.deg)
    # Sky-plane motion over the short survey baseline; no assumed distance or
    # radial velocity. The result is used only for second-of-arc association.
    rate = math.hypot(float(pmra), float(pmdec)) * u.mas
    angle = math.atan2(float(pmra), float(pmdec)) * u.rad
    p = c.directional_offset_by(angle, rate * (new_epoch - float(epoch)))
    return p.ra.deg, p.dec.deg


def target_epoch(t):
    return numeric(t.get("ref_epoch") or t.get("coord_epoch") or t.get("epoch_jyear"))


def identify_gaia(t, source):
    ids = {v[7:] for v in target_ids(t) if re.fullmatch(r"GAIADR3[0-9]{1,19}", v)}
    if len(ids) > 1:
        raise ValueError("Conflicting Gaia DR3 target identifiers")
    explicit = next(iter(ids), None)
    a, d = numeric(t.get("ra")), numeric(t.get("dec"))
    epoch = target_epoch(t)
    if explicit:
        where = "source_id=" + explicit
    elif a is None or d is None or not 0 <= a < 360 or abs(d) > 90:
        raise ValueError("A Gaia DR3 ID or ICRS coordinates are required")
    else:
        # A known epoch and proper motion move the query center to the Gaia DR3
        # reference epoch. No invented reference epoch for submitted coordinates.
        if epoch is not None:
            a, d = position_at(a, d, t.get("pmra"), t.get("pmdec"), epoch, 2016.0)
        elif t.get("pmra") or t.get("pmdec"):
            raise ValueError("Epoch needed for a position-only proper-motion target")
        where = f"1=CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',{a:.10f},{d:.10f},{8 / 3600:.10f}))"
    rows, audit = table(
        source,
        tap("SELECT " + GAIA_COLS + " FROM gaiadr3.gaia_source WHERE " + where),
        GAIA_COLS,
    )
    source.info["identity_rows"] = len(rows)
    if explicit:
        if len(rows) != 1 or rows[0]["source_id"] != explicit:
            raise ValueError("Requested Gaia DR3 source ID was not uniquely returned")
        row = rows[0]
        if a is not None and d is not None and epoch is not None:
            ra, dec = position_at(
                row["ra"],
                row["dec"],
                row["pmra"],
                row["pmdec"],
                row["ref_epoch"],
                epoch,
            )
            if separation(a, d, ra, dec) > 3:
                raise ValueError(
                    "Gaia DR3 identifier and supplied epoch coordinates disagree"
                )
        return row, "exact_identifier", audit
    found = sorted(
        ((separation(a, d, r["ra"], r["dec"]), r) for r in rows), key=lambda s: s[0]
    )
    if not found or found[0][0] > 0.6:
        raise ValueError(
            "No Gaia DR3 counterpart within 0.6 arcsec; verify the catalog epoch and proper motion"
        )
    if len(found) > 1 and found[1][0] < 2.0:
        raise ValueError("Ambiguous Gaia DR3 counterparts within 2 arcsec")
    row = found[0][1]
    if (
        epoch is None
        and math.hypot(numeric(row["pmra"]) or 0, numeric(row["pmdec"]) or 0) > 50
    ):
        raise ValueError(
            "High-proper-motion Gaia counterpart requires a common position epoch or explicit Gaia DR3 ID"
        )
    return row, "unique_position", audit


def solution_kind(table_name, model):
    if table_name == "nss_non_linear_spectro" or model.startswith(
        ("SB1", "SB2", "TrendSB")
    ):
        return "spectroscopy"
    if model.startswith("Eclipsing"):
        return "catalog"
    return "astrometry"


def catalogue_record(label, identifier, kind, url, **kw):
    return {
        "source": label,
        "obs_id": identifier,
        "title": kw.pop("title", identifier),
        "kind": kind,
        "url": url,
        "access_url": url,
        "data_rights": "public",
        **kw,
    }


def gaia_observations(target, cache):
    service = Source("Gaia DR3 source identification (identity only)", cache)
    sources = [service.info]
    out = []
    try:
        row, association, ident = identify_gaia(target, service)
    except (ValueError, OSError, ET.ParseError) as exc:
        service.fail(exc)
        return out, sources, None
    sid = row["source_id"]
    alias = "Gaia DR3 " + sid
    context = {k: numeric(row.get(k)) for k in ASTROMETRY}
    service.info["astrometric_context"] = {
        "source_id": sid,
        "ref_epoch": numeric(row["ref_epoch"]),
        **context,
        "url": ident["url"],
    }
    service.info["detail"] = (
        f"{alias} verified. Published parallax, proper motion and goodness of fit are catalog constraints; this identity lookup supplies no epoch astrometry."
    )

    def entries(name):
        src = Source(name, cache)
        sources.append(src.info)
        return src

    if int(row["non_single_star"] or 0) > 0:

        def run_nss(tab):
            src = Source("Gaia DR3 " + tab, cache)
            try:
                cols = "source_id,nss_solution_type"
                if tab == "nss_two_body_orbit":
                    cols += ",period,period_error"
                source_url = tap(
                    "SELECT "
                    + cols
                    + " FROM gaiadr3."
                    + tab
                    + " WHERE source_id="
                    + sid
                )
                rows, _ = table(src, source_url, cols)
                src.info["rows"] = len(rows)
                if any(r["source_id"] != sid for r in rows):
                    raise ValueError("NSS source identifier mismatch")
                full = tap("SELECT * FROM gaiadr3." + tab + " WHERE source_id=" + sid)
                items = [
                    catalogue_record(
                        "Gaia DR3",
                        sid + "/" + tab + "/" + r["nss_solution_type"],
                        solution_kind(tab, r["nss_solution_type"]),
                        full,
                        title="Gaia DR3 published "
                        + r["nss_solution_type"]
                        + " solution for "
                        + alias,
                        association=association,
                        solution_type=r["nss_solution_type"],
                        period_days=numeric(r.get("period")),
                        period_error_days=numeric(r.get("period_error")),
                        target_name=alias,
                        s_ra=float(row["ra"]),
                        s_dec=float(row["dec"]),
                        measurement_metadata_url=source_url,
                        analysis_status="Published non-single-star model. Companion identity and planetary mass require independent investigation.",
                    )
                    for r in rows
                ]
            except (ValueError, OSError, ET.ParseError) as exc:
                src.fail(exc)
                items = []
            return items, src.info

        with ThreadPoolExecutor(max_workers=4) as pool:
            for items, info in pool.map(run_nss, NSS_TABLES):
                out.extend(items)
                sources.append(info)
    else:
        src = entries("Gaia DR3 non-single-star solutions")
        src.info.update(
            rows=0, detail="Matched source has non_single_star=0 in Gaia DR3."
        )
    if row["has_epoch_photometry"].lower() not in {"1", "t", "true"}:
        src = entries("Gaia DR3 epoch photometry")
        src.info.update(
            rows=0, detail="Matched source has has_epoch_photometry=false in Gaia DR3."
        )
        return out, sources, row
    src = entries("Gaia DR3 DataLink")
    linkurl = DATALINK + "?" + urlencode({"ID": sid})
    try:
        links, _ = table(src, linkurl, "ID,access_url,semantics,description")
        if not any(
            r["ID"] == sid and "epoch_photometry" in r["access_url"] for r in links
        ):
            raise ValueError(
                "Publisher did not return the source's epoch photometry DataLink"
            )
        src.info["rows"] = sum(
            r["ID"] == sid and "epoch_photometry" in r["access_url"] for r in links
        )
    except (ValueError, OSError, ET.ParseError) as exc:
        src.fail(exc)

    def run_band(b):
        src = Source("Gaia DR3 epoch photometry " + b, cache)
        f = "F" + b
        timecol = "Time" + b
        flags = {b + "rVFlag": "0"}
        flags.update({"NG": ">0"} if b == "G" else {b + "rFlag": "0", b + "uFlag": "0"})
        cols = ["Source", "TransitID", timecol, f, "e_" + f, *flags]
        url = (
            VIZ
            + "?"
            + urlencode(
                {
                    "-source": "I/355/epphot",
                    "Source": sid,
                    "-out.max": "unlimited",
                    "-out": ",".join(cols),
                    **flags,
                }
            )
        )
        try:
            samples, audit = table(src, url, ",".join(cols))
            if any(
                s["Source"] != sid
                or any(
                    (s[k] != "0" if v == "0" else not (numeric(s[k]) or 0) > 0)
                    for k, v in flags.items()
                )
                for s in samples
            ):
                raise ValueError(
                    "Returned Gaia source or photometry rejection flags disagree with the request"
                )
            src.info["rows"] = len(samples)
            if not samples:
                return [], src.info
            record = catalogue_record(
                "Gaia DR3",
                sid + "/epoch/" + b,
                "photometry",
                url,
                title=f"{alias} {b} calibrated epoch fluxes",
                association=association,
                target_name=alias,
                verified_catalog_alias=alias,
                alias_evidence_url=ident["url"],
                instrument="Gaia",
                band="Gaia " + b,
                columns={
                    "Source": {"id_namespace": "GAIA DR3"},
                    f: {"unit": "electron/s", "band": "Gaia " + b},
                    "e_" + f: {"unit": "electron/s"},
                },
                file=audit["path"],
                sha256=audit["sha256"],
                access_format="application/x-votable+xml",
                reported_observations=len(samples),
                datalink_url=linkurl,
                quality_constraints=flags,
                documentation_url="https://gea.esac.esa.int/archive/documentation/GDR3/Gaia_archive/chap_datamodel/sec_dm_photometry/ssec_dm_epoch_photometry.html",
            )
            return [record], src.info
        except (ValueError, OSError, ET.ParseError) as exc:
            src.fail(exc)
            return [], src.info

    with ThreadPoolExecutor(max_workers=3) as pool:
        for items, info in pool.map(run_band, ("G", "BP", "RP")):
            out.extend(items)
            sources.append(info)
    return out, sources, row


def wise_observations(target, cache, gaia):
    src = Source("IRSA NEOWISE-R single-exposure source database", cache)
    try:
        info = gaia or target
        a, d = numeric(info.get("ra")), numeric(info.get("dec"))
        if a is None or d is None or not 0 <= a < 360 or abs(d) > 90:
            raise ValueError("NEOWISE discovery requires ICRS sky coordinates")
        epoch = numeric(info.get("ref_epoch")) or target_epoch(target)
        pmra, pmdec = numeric(info.get("pmra")), numeric(info.get("pmdec"))
        if epoch is not None:
            a, d = position_at(a, d, pmra, pmdec, epoch, 2019.0)
        motion = (
            math.hypot(pmra, pmdec) if pmra is not None and pmdec is not None else 0.0
        )
        # Cover the complete 2013.9–2024.58 reactivation mission, including
        # a six-year displacement in either direction around the mid-epoch.
        radius = 8 + 6 * motion / 1000
        url = (
            WISE
            + "?"
            + urlencode(
                {
                    "catalog": "neowiser_p1bs_psd",
                    "spatial": "Cone",
                    "objstr": f"{a:.10f} {d:+.10f}",
                    "radius": f"{radius:.5f}",
                    "radunits": "arcsec",
                    "outfmt": 3,
                    "selcols": WISE_COLS,
                }
            )
        )
        samples, audit = table(src, url, WISE_COLS)
        src.info["rows"] = len(samples)
        if not samples:
            return [], src.info
        scanned = {}
        for r in samples:
            mjd = numeric(r["mjd"])
            if mjd is not None and r["source_id"] and r["source_id"] not in scanned:
                scanned[r["source_id"]] = r
        if not scanned:
            raise ValueError(
                "Archive cone returned no identifiable, dated detection rows"
            )
        rows = list(scanned.values())
        near = []
        if epoch is not None and motion > 0:
            dates = Time(
                [float(r["mjd"]) for r in rows], format="mjd", scale="utc"
            ).jyear
            ra, dec = position_at(
                float(info["ra"]), float(info["dec"]), pmra, pmdec, epoch, dates
            )
        else:
            ra, dec = [a] * len(rows), [d] * len(rows)
        for i, r in enumerate(rows):
            if separation(ra[i], dec[i], r["ra"], r["dec"]) <= 2:
                near.append(r)
        mjds = [float(r["mjd"]) for r in rows]
        quality = {}
        for i, band in enumerate(("w1", "w2")):
            quality[band] = sum(
                len(r["cc_flags"]) > i
                and r["cc_flags"][i] == "0"
                and len(r["ph_qual"]) > i
                and r["ph_qual"][i] in "AB"
                and (numeric(r["qual_frame"]) or 0) > 0
                and (numeric(r["qi_fact"]) or 0) > 0
                and (numeric(r["saa_sep"]) or 0) > 0
                and numeric(r[band + "sat"]) == 0
                and numeric(r[band + "mpro"]) is not None
                and (numeric(r[band + "sigmpro"]) or 0) > 0
                for r in near
            )
        record = catalogue_record(
            "IRSA NEOWISE-R",
            "neowiser_p1bs_psd/" + f"{a:.7f},{d:+.7f}",
            "photometry",
            url,
            title=f"NEOWISE W1/W2: {len(rows)} individual infrared detections in the target field; {len(near)} within 2 arcsec of its track",
            association="field/position only; WISE blending and spacecraft time correction need review",
            reported_observations=len(rows),
            near_track_detections=len(near),
            screened_band_counts=quality,
            s_ra=a,
            s_dec=d,
            cone_radius_arcsec=radius,
            t_min=min(mjds),
            t_max=max(mjds),
            file=audit["path"],
            sha256=audit["sha256"],
            access_format="application/x-votable+xml",
            analysis_status="Individual detections, not a verified source light curve. Resolve blends, saturation and spacecraft location, and apply documented exposure timing corrections before joining optical data.",
            documentation_url="https://irsa.ipac.caltech.edu/data/WISE/docs/release/NEOWISE/expsup/sec2_2.html",
        )
        return [record], src.info
    except (ValueError, OSError, ET.ParseError) as exc:
        src.fail(exc)
        return [], src.info


def gather_observations(target, cache):
    archive = Cache(cache)
    gaia, sources, anchor = gaia_observations(target, archive)
    wise, source = wise_observations(target, archive, anchor)
    sources.append(source)
    return {
        "scope": "Gaia DR3 published NSS solutions and available epoch photometry; IRSA NEOWISE-R single-exposure W1/W2 source detections. Gaia identity rows create no measured products.",
        "status": "complete"
        if all(s["status"] == "complete" for s in sources)
        else "partial",
        "checked_at": datetime.now(UTC).isoformat(),
        "sources": sources,
        "observations": gaia + wise,
    }
