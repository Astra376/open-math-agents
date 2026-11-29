"""ZTF DR24 PSF photometry. Archive IDs and files are pinned to the same release.

IRSA API: https://irsa.ipac.caltech.edu/docs/program_interface/ztf_lightcurve_api.html
Object table and data model (esp. sections 10 and 12c):
https://irsa.ipac.caltech.edu/data/ZTF/docs/releases/dr24/ztf_release_notes_dr24.pdf
"""

import csv
import hashlib
import io
import math
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
from astropy import units as u
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.time import Time
from astropy.utils import iers

TAP = "https://irsa.ipac.caltech.edu/TAP/sync"
LIGHTCURVES = "https://irsa.ipac.caltech.edu/cgi-bin/ZTF/nph_light_curves"
BULK = "https://irsa.ipac.caltech.edu/data/ZTF/lc/lc_dr24"
TABLE = "ztf_objects_dr24"
BANDS = {1: "g", 2: "r", 3: "i"}
PALOMAR = EarthLocation.from_geodetic(-116.85890 * u.deg, 33.35732 * u.deg, 1700 * u.m)
MIB = 1024**2


def _catalog_name(target):
    for key in ("catalog_id", "name", "id"):
        match = re.fullmatch(
            r"(?i)(TIC|KIC|EPIC)[ -]?(\d+)", str(target.get(key, "")).strip()
        )
        if match:
            return f"{match[1].upper()} {int(match[2])}"
    raise ValueError("ZTF matching needs a catalogued host identifier.")


def _coord(ra, dec):
    ra, dec = float(ra), float(dec)
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("Invalid equatorial catalog coordinates.")
    return SkyCoord(ra=ra * u.deg, dec=dec * u.deg, frame="icrs")


def _pointing(target):
    pos = _coord(target["ra"], target["dec"])
    pm = (target.get("pmra"), target.get("pmdec"), target.get("coord_epoch"))
    if all(x is None for x in pm):
        return (
            pos,
            "Catalog position; proper motion unavailable. Only a subarcsecond isolated association is admitted.",
        )
    if any(x is None for x in pm):
        raise ValueError(
            "Partial proper motion or missing coordinate epoch; manual match required."
        )
    pmra, pmdec, epoch = map(float, pm)
    if not all(map(math.isfinite, (pmra, pmdec, epoch))) or not 1800 < epoch < 2100:
        raise ValueError("Invalid proper motion or Julian coordinate epoch.")
    # ZTF reference stacks are field dependent. Fast movers can cross our isolation
    # radius during this release and require an epoch-resolved match.
    if math.hypot(pmra, pmdec) > 100:
        raise ValueError(
            "Large proper motion; require epoch-specific reference-stack matching."
        )
    motion = SkyCoord(
        ra=pos.ra,
        dec=pos.dec,
        pm_ra_cosdec=pmra * u.mas / u.yr,
        pm_dec=pmdec * u.mas / u.yr,
        obstime=Time(epoch, format="jyear"),
    )
    return motion.apply_space_motion(
        new_obstime=Time(2021, format="jyear")
    ), "ICRS proper motion propagated to J2021 for the ZTF reference comparison."


def _urls(oid, field, ccd, quadrant, band):
    if not (
        0 < oid < 10**17
        and 0 < field < 10000
        and 1 <= ccd <= 16
        and 1 <= quadrant <= 4
        and band in BANDS.values()
    ):
        raise ValueError("Invalid ZTF object table identifiers.")
    primary = (
        LIGHTCURVES
        + "?"
        + urlencode({"ID": oid, "COLLECTION": "ztf_dr24", "FORMAT": "csv"})
    )
    filename = f"ztf_{field:06d}_z{band}_c{ccd:02d}_q{quadrant}_dr24.parquet"
    return primary, f"{BULK}/{field // 1000}/field{field:06d}/{filename}"


def _select(target, rows, position):
    neighbors = []
    for row in rows:
        obj = _coord(row["ra"], row["dec"])
        distance = float(position.separation(obj).arcsec)
        neighbors.append(
            {
                "oid": int(row["oid"]),
                "field": int(row["field"]),
                "ccd": int(row["ccdid"]),
                "quadrant": int(row["qid"]),
                "band": BANDS[int(row["fid"])],
                "ra": float(row["ra"]),
                "dec": float(row["dec"]),
                "nobs": int(row["nobsrel"]),
                "separation_arcsec": round(distance, 5),
            }
        )
    nearby = [r for r in neighbors if r["separation_arcsec"] <= 2.5]
    matched = [r for r in nearby if r["separation_arcsec"] <= 0.75]
    if not matched:
        return [], neighbors, "no_match"
    # A second object in one reference image is positive evidence of crowding;
    # different colors or overlapping field IDs on their own are perfectly normal.
    slots = {(r["field"], r["ccd"], r["quadrant"], r["band"]) for r in matched}
    if (
        len(matched) != len(nearby)
        or len(slots) != len(matched)
        or any(
            _coord(a["ra"], a["dec"]).separation(_coord(b["ra"], b["dec"])).arcsec > 0.9
            for i, a in enumerate(matched)
            for b in matched[i + 1 :]
        )
    ):
        return [], neighbors, "ambiguous"
    name = _catalog_name(target)
    products = []
    for record in sorted(matched, key=lambda r: r["oid"]):
        if record["nobs"] == 0:
            continue
        oid, band = record["oid"], record["band"]
        url, bulk = _urls(oid, record["field"], record["ccd"], record["quadrant"], band)
        products.append(
            {
                **record,
                "expected_target": name,
                "url": url,
                "bulk_url": bulk,
                "filename": f"ztf_dr24_{oid}_{band}.csv",
                "format": "ztf",
                "mission": "ZTF",
                "pipeline": "IRSA DR24 PSF",
                "segment": oid,
                "segment_type": "object",
                "exposure_group": "ZTF-" + band,
                "match_method": "isolated positional association",
            }
        )
    return products, neighbors, "matched" if products else "no_released_photometry"


def _latest_public_release(timeout):
    """IRSA advertises public DR object tables in the TAP schema."""
    query = "SELECT table_name FROM TAP_SCHEMA.tables WHERE table_name LIKE 'ztf_objects_dr%'"
    url = TAP + "?" + urlencode({"QUERY": query, "FORMAT": "csv"})
    with urlopen(url, timeout=timeout) as response:
        data = response.read(8193)
    if len(data) > 8192:
        raise ValueError("Oversized IRSA release index")
    records = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    releases = [
        int(match[1])
        for row in records
        if (
            match := re.fullmatch(
                r"ztf_objects_dr(\d+)", str(row.get("table_name", ""))
            )
        )
    ]
    if not releases:
        raise ValueError("IRSA returned no recognizable public release table.")
    return max(releases), url


def discover_products(target, *, timeout=25):
    """Resolved sources only. 'complete' refers solely to this DR24 cone query."""
    source = {"archive": "IRSA ZTF DR24", "collection": TABLE}
    result = {
        "status": "unavailable",
        "products": [],
        "sources": [source],
        "nearby": [],
    }
    try:
        _catalog_name(target)
        position, astrometry = _pointing(target)
    except (ValueError, TypeError, KeyError) as exc:
        source.update(status="unsupported", detail=str(exc))
        result["status"] = "partial"
        return result
    query = (
        f"SELECT TOP 65 oid,ra,dec,field,ccdid,qid,fid,nobsrel FROM {TABLE} WHERE 1="
        f"CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',{position.ra.deg:.9f},"
        f"{position.dec.deg:.9f},{5 / 3600:.10f}))"
    )
    url = TAP + "?" + urlencode({"QUERY": query, "FORMAT": "csv"})
    source.update(query_url=url, astrometry=astrometry, cone_radius_arcsec=5.0)
    try:
        latest, release_url = _latest_public_release(timeout)
        source.update(
            latest_public_release=latest,
            release_index_url=release_url,
            searched_release=24,
        )
        if latest != 24:
            source["release_warning"] = (
                f"Newest listed public release is DR{latest}; this reader has been validated against DR24."
            )
    except (OSError, ValueError, csv.Error) as exc:
        source.update(
            latest_public_release=None,
            searched_release=24,
            release_warning="Could not verify IRSA's current public release: "
            + str(exc)[:180],
        )
    try:
        with urlopen(url, timeout=timeout) as response:
            payload = response.read(65537)
        if len(payload) > 65536:
            raise ValueError("IRSA response exceeded the catalogue row budget.")
        objects = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))
        if not {"oid", "ra", "dec", "field", "ccdid", "qid", "fid", "nobsrel"}.issubset(
            objects.fieldnames or []
        ):
            raise ValueError("IRSA returned no valid object table.")
        rows = list(objects)
        if len(rows) >= 65:
            result["status"] = "partial"
            source.update(status="crowded_or_truncated", row_count=len(rows))
            return result
        products, neighbors, comparison = _select(target, rows, position)
    except (OSError, ValueError, TypeError, KeyError, csv.Error) as exc:
        source.update(status="unavailable", detail=str(exc)[:240])
        return result
    source.update(
        status=comparison,
        row_count=len(rows),
        selected=len(products),
        sha256=hashlib.sha256(payload).hexdigest(),
    )
    if not rows:
        source["detail"] = (
            "No DR24 object in this cone; this does not establish detector footprint or exclude a moving target."
        )
    result.update(
        status="partial"
        if comparison == "ambiguous" or "release_warning" in source
        else "complete",
        products=products,
        nearby=neighbors,
    )
    return result


def _retrieve(url, path, maximum, *, parquet, timeout, epochs=None):
    if path.is_file():
        if path.stat().st_size > maximum:
            raise ValueError("Cached input exceeds the byte budget.")
        return path
    # Check response headers before reading shared files that can be gigabytes.
    tmp = None
    try:
        with urlopen(Request(url), timeout=timeout) as response:
            size = response.headers.get("Content-Length")
            if size and int(size) > maximum:
                raise ValueError(
                    f"Source is {size} bytes; configured limit is {maximum}."
                )
            if not response.geturl().startswith("https://irsa.ipac.caltech.edu/"):
                raise ValueError("Unexpected archive redirect.")
            with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
                tmp = Path(handle.name)
                size = 0
                while chunk := response.read(65536):
                    size += len(chunk)
                    if size > maximum:
                        raise ValueError("Archive file exceeds the byte budget.")
                    handle.write(chunk)
        with tmp.open("rb") as f:
            if parquet:
                if f.read(4) != b"PAR1":
                    raise ValueError("No Parquet file returned by IRSA.")
                f.seek(-4, 2)
                if f.read(4) != b"PAR1":
                    raise ValueError("Incomplete IRSA Parquet file.")
            else:
                columns = f.readline(2048).decode("utf-8-sig").strip().split(",")
                if not {"oid", "hjd", "magerr", "catflags", "filtercode"}.issubset(
                    columns
                ):
                    raise ValueError("No valid ZTF CSV returned by IRSA.")
                if sum(1 for line in f if line.strip()) != epochs:
                    raise ValueError("IRSA CSV is incomplete for this public release.")
        os.replace(tmp, path)
        return path
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def download_product(product, cache, byte_limit=None):
    """Try the compact all-epochs API; cap and share physical Parquet downloads."""
    primary, bulk = _urls(
        int(product["oid"]),
        int(product["field"]),
        int(product["ccd"]),
        int(product["quadrant"]),
        product["band"],
    )
    if product["url"] != primary or product["bulk_url"] != bulk:
        raise ValueError("Unrecognized IRSA archive URL.")
    cache = Path(cache) / "ztf-dr24"
    cache.mkdir(exist_ok=True, parents=True)
    snapshot = cache / bulk.rsplit("/", 1)[-1]
    per_object = cache / f"oid-{product['oid']}.csv"
    user_ceiling = math.inf if byte_limit is None else byte_limit
    shared_ceiling = min(int(os.getenv("ZTF_BULK_MAX_MIB", "32")) * MIB, user_ceiling)

    def choose(path, mode, url):
        product.update(retrieval=mode, data_url_used=url)
        return path

    if per_object.is_file() or not (
        snapshot.is_file() and snapshot.stat().st_size <= shared_ceiling
    ):
        try:
            path = _retrieve(
                primary,
                per_object,
                min(16 * MIB, user_ceiling),
                parquet=False,
                timeout=25,
                epochs=product["nobs"],
            )
            return choose(path, "IRSA per-object CSV", primary)
        except (ValueError, OSError) as exc:
            primary_error = str(exc)
    else:
        primary_error = "A cached shared release file is available."
    if shared_ceiling <= 0:
        raise ValueError(
            "Per-object retrieval failed and bulk fallback is disabled: "
            + primary_error
        )
    try:
        path = _retrieve(bulk, snapshot, shared_ceiling, parquet=True, timeout=45)
    except (ValueError, OSError) as exc:
        raise ValueError(
            f"ZTF object download: {primary_error}; shared release fallback: {exc}"
        ) from exc
    return choose(path, "IRSA object-filtered shared Parquet", bulk)


def _parquet_rows(path, product):
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    cols = [
        "objectid",
        "filterid",
        "fieldid",
        "rcid",
        "objra",
        "objdec",
        "nepochs",
        "hmjd",
        "mag",
        "magerr",
        "catflags",
    ]
    parquet = pq.ParquetFile(path)
    if not set(cols).issubset(parquet.schema_arrow.names):
        raise ValueError("Expected the official DR24 Parquet schema.")
    oid = int(product["oid"])
    # Check only the cheap ID column to choose candidate row groups. Chunk the
    # list columns so a shared release file cannot exhaust memory on decompression.
    for group in range(parquet.num_row_groups):
        identifiers = parquet.read_row_group(group, columns=["objectid"]).column(0)
        if pc.index(identifiers, oid).as_py() < 0:
            continue
        for part in parquet.iter_batches(
            batch_size=128, row_groups=[group], columns=cols
        ):
            matches = part.filter(pc.equal(part.column("objectid"), oid)).to_pylist()
            if not matches:
                continue
            row = matches[0]
            if (
                len(matches) != 1
                or BANDS.get(row["filterid"]) != product["band"]
                or row["fieldid"] != product["field"]
                or row["rcid"] != 4 * (product["ccd"] - 1) + product["quadrant"] - 1
                or _coord(row["objra"], row["objdec"])
                .separation(_coord(product["ra"], product["dec"]))
                .arcsec
                > 0.4
            ):
                raise ValueError(
                    "ZTF release row disagrees with the catalogue identity."
                )
            if row["nepochs"] != product["nobs"] or any(
                len(row[k]) != row["nepochs"]
                for k in ("hmjd", "mag", "magerr", "catflags")
            ):
                raise ValueError(
                    "Light curve is truncated or mismatched to the DR24 object table."
                )
            return (
                np.array(row["hmjd"], float) + 2400000.5,
                np.array(row["mag"], float),
                np.array(row["magerr"], float),
                np.array(row["catflags"], int),
                None,
                None,
            )
    raise ValueError("Object absent from its pinned IRSA Parquet file.")


def _csv_rows(path, product):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        keys = {
            "oid",
            "expid",
            "hjd",
            "mag",
            "magerr",
            "catflags",
            "filtercode",
            "ra",
            "dec",
        }
        if not keys.issubset(reader.fieldnames or []):
            raise ValueError("Missing calibrated IRSA light curve columns.")
        rows = list(reader)
    if len(rows) != product["nobs"]:
        raise ValueError("IRSA epoch count differs from the pinned object table.")
    if any(
        int(r["oid"]) != product["oid"] or r["filtercode"] != "z" + product["band"]
        for r in rows
    ):
        raise ValueError("Object ID/filter mismatch in downloaded ZTF photometry.")
    hjd, mag, err, flags, ids = [
        np.array([r[k] for r in rows], dtype=dtype)
        for k, dtype in [
            ("hjd", float),
            ("mag", float),
            ("magerr", float),
            ("catflags", int),
            ("expid", np.int64),
        ]
    ]
    ok = (flags == 0) & np.isfinite(mag) & np.isfinite(err) & (err > 0)
    if np.any(ok):
        ra = np.array([r["ra"] for r in rows], float)[ok]
        dec = np.array([r["dec"] for r in rows], float)[ok]
        positions = SkyCoord(ra=ra * u.deg, dec=dec * u.deg)
        if (
            not np.nanmedian(
                positions.separation(_coord(product["ra"], product["dec"])).arcsec
            )
            <= 1.0
        ):
            raise ValueError(
                "IRSA epoch centroids are inconsistent with the matched object."
            )
    integration = [
        float(r["exptime"])
        for r in rows
        if r.get("exptime") and math.isfinite(float(r["exptime"]))
    ]
    return hjd, mag, err, flags, ids, (np.median(integration) if integration else None)


def _to_bjd(hjd, pointing):
    # The archived HJD/HMJD are heliocentric UT exposure midpoints. Invert the
    # heliocentric light-time to the observatory first, then convert UTC->TDB
    # and apply the *barycentric* correction once. No half-exposure is added.
    with iers.conf.set_temp("auto_download", False):
        observing = Time(hjd, format="jd", scale="utc", location=PALOMAR)
        for _ in range(2):
            corrected = hjd - observing.light_travel_time(
                pointing, kind="heliocentric"
            ).to_value(u.day)
            observing = Time(corrected, format="jd", scale="utc", location=PALOMAR)
        return (
            observing.tdb + observing.light_travel_time(pointing, kind="barycentric")
        ).jd


def read_product(path, product, target):
    """Return sorted quality-screened flux and 1-sigma errors in BJD_TDB."""
    with Path(path).open("rb") as f:
        is_parquet = f.read(4) == b"PAR1"
    if _catalog_name(target) != product["expected_target"]:
        raise ValueError("Wrong stellar dossier for this ZTF product.")
    pos, _ = _pointing(target)
    object_pos = _coord(product["ra"], product["dec"])
    if pos.separation(object_pos).arcsec > 0.75:
        raise ValueError("ZTF positional crossmatch has changed.")
    hjd, mag, err, flags, obsids, exptime = (
        _parquet_rows if is_parquet else _csv_rows
    )(path, product)
    good = (
        (flags == 0)
        & np.isfinite(hjd)
        & (hjd > 2458100)
        & (hjd < 2500000)
        & np.isfinite(mag)
        & np.isfinite(err)
        & (err > 0)
    )
    ids = np.nonzero(good)[0]
    if not len(ids):
        raise ValueError("No unflagged ZTF epochs with finite photometry.")
    # Two rows in one exposure are a single observation. Pick the lower error
    # before sorting. Bulk files round midpoint HMJD to 0.00001 days.
    order = ids[np.argsort(err[ids], kind="stable")]
    seen = set()
    retained = []
    for idx in order:
        token = (
            int(obsids[idx]) if obsids is not None else round(float(hjd[idx]) * 100000)
        )
        if token not in seen:
            seen.add(token)
            retained.append(idx)
    idx = np.array(sorted(retained, key=lambda i: hjd[i]), int)
    _, first = np.unique(hjd[idx], return_index=True)
    idx = idx[first]
    times = _to_bjd(hjd[idx], object_pos)
    zero = float(np.median(mag[idx]))
    flux = 10 ** (-0.4 * (mag[idx] - zero))
    sigma = flux * (math.log(10) / 2.5) * err[idx]
    header = {
        "header_target": product["expected_target"],
        "segment": product["oid"],
        "archive_object_id": product["oid"],
        "mission": "ZTF",
        "band": product["band"],
        "normalization_magnitude": zero,
        "rows_before_quality": len(mag),
        "rows_rejected": len(mag) - len(idx),
        "quality_column": "catflags == 0",
        "flux_column": "ZTF PSF mag; per-field/band median-normalized linear flux",
        "exposure_days": float(exptime or 30.0) / 86400.0,
        "exposure_duration_source": "median reported exposure"
        if exptime
        else "nominal public exposure; individual duration unavailable",
        "time_conversion": "HJD_UTC mid-exposure to topocentric UTC to BJD_TDB (Palomar P48, Astropy ERFA)",
    }
    return (times, flux, sigma, None), header
