"""Read self-described, target-attributable archive time series without network access.

inspect_product(path, observation, target) returns normalized series or explicit
specialist_followup reasons. Observation metadata must come from the publisher.
A query center, observation footprint or requested target is never an attribution.
"""

import csv
import gzip
import hashlib
import io
import os
import re
import shutil
import tempfile
from itertools import islice
from pathlib import Path

import numpy as np
from astropy import units as u
from astropy.coordinates import EarthLocation, SkyCoord
from astropy.io import fits, votable
from astropy.table import Table, vstack
from astropy.time import Time
from astropy.utils import iers

DEFAULT_BUFFER_BYTES = 96 * 1024 * 1024
DEFAULT_SELECTED_ROWS = 1_000_000
DEFAULT_CHUNK_ROWS = 32_000


class Review(ValueError):
    """The input cannot be interpreted unambiguously by this reader."""


def key(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def chars(value):
    if np.ma.is_masked(value) or value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return str(value).strip()


def fields(dictionary):
    return {key(k): v for k, v in dictionary.items() if v is not None}


def number_column(col):
    try:
        arr = np.ma.asarray(col, dtype=float)
        if arr.ndim != 1:
            raise Review("Per-observation measurements must be scalar")
        return arr.filled(np.nan)
    except (TypeError, ValueError):
        raise Review("Non-numeric or nonscalar measurement column") from None


def strings(col):
    return np.asarray([chars(v) for v in col])


def col_unit(value):
    try:
        if value in ("e-/s", "electrons/s", "electron/s"):
            return u.electron / u.s
        if chars(value).lower() in ("relative", "normalized", "1"):
            return u.dimensionless_unscaled
        return u.Unit(value)
    except (TypeError, ValueError):
        raise Review(f"Unrecognized measurement unit {value!r}") from None


def params(item):
    return {key(p.name or p.ID): p.value for p in getattr(item, "params", [])}


def xml_tables(payload):
    # Even a trusted catalogue can link an external STREAM. Downloads belong
    # to the orchestration layer and must not be initiated by a table reader.
    if re.search(
        rb"<!\s*(DOCTYPE|ENTITY)\b|<(?:\w+:)?STREAM\b[^>]*\bhref\s*=",
        payload,
        re.IGNORECASE | re.DOTALL,
    ):
        raise Review(
            "External XML entities or data references require specialist retrieval"
        )
    doc = votable.parse(io.BytesIO(payload), verify="ignore")
    systems = {s.ID: s for s in doc.iter_timesys()}
    coordinates = {s.ID: s for s in doc.iter_coosys()}

    def walk(resources, inherited):
        for r in resources:
            meta = {**inherited, **params(r)}
            for node in r.tables:
                table = node.to_table(use_names_over_ids=False)
                spec = {}
                for name, field in zip(table.colnames, node.fields):
                    entry = {
                        "name": field.name or name,
                        "unit": str(field.unit or ""),
                        "ucd": field.ucd or "",
                        "description": field.description or "",
                    }
                    system = systems.get(field.ref)
                    if system:
                        entry.update(
                            timescale=system.timescale,
                            refposition=system.refposition,
                            timeorigin=system.timeorigin,
                        )
                    coordinate = coordinates.get(field.ref)
                    if coordinate:
                        entry["coordinate_system"] = coordinate.system
                    spec[name] = entry
                # A title that explicitly attributes the entire measurement
                # table to one target is file-level metadata. A catalog title
                # or an incidental mention of a name in a paper is not.
                title = chars(node.description)
                title_meta = {}
                match = re.fullmatch(
                    r"[^,;:]{0,85}?(?:photometric data|photometric fluxes|photometry|light curves?|radial velocities) (?:of|for) ([a-zA-Z0-9][a-zA-Z0-9 .+_-]{0,58})",
                    title,
                    re.IGNORECASE,
                )
                if match and not re.search(
                    r"\b(?:and|from|with|by)\b", match[1], re.IGNORECASE
                ):
                    title_meta["object"] = match[1].strip()
                camera = re.match(
                    r"^([A-Z][A-Z0-9-/]+) ([A-Za-z][A-Za-z0-9'′]*)-band\b", title
                )
                if camera:
                    title_meta.update(instrume=camera[1], filter=camera[2])
                yield table, {**title_meta, **meta, **params(node)}, spec
            yield from walk(r.resources, meta)

    if any(
        key(getattr(i, "name", "")) == "querystatus" and chars(i.value).upper() != "OK"
        for i in doc.iter_info()
    ):
        raise Review("VOTable publisher reports an incomplete or failed query")
    yield from walk(doc.resources, params(doc))


def selected_chunks(chunks, published, spec, observation, target, selected_rows):
    """Scan the full ordered input before normalizing, selecting declustered star IDs.

    Position-only multi-source cone disambiguation needs the entire beam and
    cannot be evaluated independently per chunk. Defer it when it will not fit.
    """
    ids = target_ids(target)
    fixed = {identifier(published[k], ns) for k, ns in IDCOLS.items() if k in published}
    parts = []
    n_selected = 0
    fallback = []
    n_full = 0
    for table in chunks:
        n_full += len(table)
        if n_full <= selected_rows:
            fallback.append(table)
        else:
            fallback.clear()
        d = descriptor(table, spec, observation)
        row_ids = [
            (n, c.get("id_namespace") or IDCOLS.get(c["label"], ""))
            for n, c in d.items()
            if c["label"] in IDCOLS
            or c["ucd"][0] == "meta.id"
            and "meta.main" in c["ucd"]
        ]
        if row_ids:
            keep = np.zeros(len(table), bool)
            for n, ns in row_ids:
                keep |= np.array(
                    [identifier(v, ns) in ids for v in table[n]], dtype=bool
                )
            picked = table[keep]
        elif fixed & ids:
            picked = table
        else:
            continue
        if len(picked):
            n_selected += len(picked)
            if n_selected > selected_rows:
                raise Review(
                    f"Target series exceeds {selected_rows} retained rows. Set EXOPLANET_VO_SELECTED_ROWS higher or reduce this product out of core; no truncated series was analyzed"
                )
            parts.append(picked)
    tables = fallback if n_full <= selected_rows else parts
    if not tables:
        raise Review(
            "Large product has no verified in-file identifier match. Position-only source identity needs a full cone check; increase EXOPLANET_VO_SELECTED_ROWS or process out of core"
        )
    return vstack(tables, metadata_conflicts="silent") if len(tables) > 1 else tables[0]


def fits_tables(path, observation, target, selected_rows, chunk_rows):
    with fits.open(path, memmap=True) as hdus:
        for hdu in hdus:
            if not isinstance(hdu, (fits.BinTableHDU, fits.TableHDU)):
                continue
            spec = {
                c.name: {
                    "name": c.name,
                    "unit": c.unit or "",
                    "ucd": hdu.header.get(f"TUCD{i}", ""),
                }
                for i, c in enumerate(hdu.columns, 1)
            }
            meta = fields({**dict(hdus[0].header), **dict(hdu.header)})
            n_rows = int(hdu.header.get("NAXIS2", 0))
            if n_rows <= min(chunk_rows, selected_rows):
                tbl = Table.read(hdu, format="fits", astropy_native=False)
            else:

                def chunks(hdu=hdu, n_rows=n_rows):
                    for off in range(0, n_rows, chunk_rows):
                        # Astropy applies TNULLn masks/scaling to the individual
                        # chunk. The physical FITS table itself stays memory-mapped.
                        sub = type(hdu)(
                            data=hdu.data[off : off + chunk_rows], header=hdu.header
                        )
                        yield Table.read(sub, format="fits", astropy_native=False)

                tbl = selected_chunks(
                    chunks(), meta, spec, observation, target, selected_rows
                )
            yield tbl, meta, spec


def csv_table(raw, observation, target, selected_rows, chunk_rows):
    # Re-serialize each logical block of CSV records for Astropy to retain
    # nulls and column type inference, including quoted fields with newlines.
    with io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as reader:
        line = reader.readline()
        if not line or line.lstrip().startswith("<") or "\x00" in line:
            raise Review("Unsupported product encoding or archive error document")
        delim = "\t" if "\t" in line else ","
        names = next(csv.reader([line], delimiter=delim))
        if len(names) < 2 or len(set(names)) != len(names):
            raise Review("Unsupported table format or duplicate CSV field names")
        records = csv.reader(reader, delimiter=delim, strict=True)

        def chunks():
            while True:
                rows = list(islice(records, chunk_rows))
                if not rows:
                    break
                if any(len(row) != len(names) for row in rows if row):
                    raise Review("CSV record width disagrees with the published header")
                buff = io.StringIO()
                writer = csv.writer(buff, delimiter=delim)
                writer.writerow(names)
                writer.writerows(rows)
                yield Table.read(
                    io.BytesIO(buff.getvalue().encode()),
                    format="ascii.basic",
                    delimiter=delim,
                    guess=False,
                )

        return selected_chunks(chunks(), {}, {}, observation, target, selected_rows)


def get_tables(path, observation, target, buffer_bytes, selected_rows, chunk_rows):
    path = Path(path)
    with path.open("rb") as test:
        zipped = test.read(2) == b"\x1f\x8b"
    with gzip.open(path, "rb") if zipped else path.open("rb") as src:
        prefix = src.read(2048).lstrip()
        src.seek(0)
        if prefix.startswith(b"SIMPLE  ="):
            if zipped:
                # Use disk for expanding FITS so a localized table can be
                # memory-mapped without allocating the complete physical file.
                with tempfile.TemporaryDirectory() as tmp:
                    unpacked = Path(tmp) / "source.fits"
                    with unpacked.open("wb") as dst:
                        while chunk := src.read(4 * 1024 * 1024):
                            if (
                                shutil.disk_usage(tmp).free
                                < len(chunk) + 32 * 1024 * 1024
                            ):
                                raise Review(
                                    "Insufficient scratch space to stream compressed FITS. Supply an expanded product on a larger volume"
                                )
                            dst.write(chunk)
                    yield from fits_tables(
                        unpacked, observation, target, selected_rows, chunk_rows
                    )
            else:
                yield from fits_tables(
                    path, observation, target, selected_rows, chunk_rows
                )
        elif (
            prefix.startswith(b"<")
            and b"VOTABLE" in prefix.upper()
            or prefix.startswith(b"# %ECSV")
        ):
            payload = src.read(buffer_bytes + 1)
            if len(payload) > buffer_bytes:
                raise Review(
                    f"Serialized VOTable/ECSV exceeds the configured {buffer_bytes}-byte parse buffer. Increase EXOPLANET_VO_BUFFER_BYTES or provide an out-of-core target extraction; no truncated series was analyzed"
                )
            if prefix.startswith(b"<"):
                yield from xml_tables(payload)
            else:
                table = Table.read(io.BytesIO(payload), format="ascii.ecsv")
                yield (
                    table,
                    fields(table.meta),
                    {
                        n: {
                            "name": n,
                            "unit": str(table[n].unit or ""),
                            "ucd": (table[n].meta or {}).get("ucd", ""),
                        }
                        for n in table.colnames
                    },
                )
        else:
            yield csv_table(src, observation, target, selected_rows, chunk_rows), {}, {}


def descriptor(table, spec, observation):
    advertised = observation.get("columns") or {}
    if isinstance(advertised, list):
        advertised = {
            i.get("name"): i
            for i in advertised
            if isinstance(i, dict) and i.get("name")
        }
    desc = {}
    for n in table.colnames:
        d = (
            dict(advertised.get(n, advertised.get(spec.get(n, {}).get("name"), {})))
            if isinstance(advertised, dict)
            else {}
        )
        d.update(
            {k: v for k, v in spec.get(n, {}).items() if v is not None and v != ""}
        )
        d["label"] = key(d.get("name") or n)
        d["ucd"] = str(d.get("ucd") or "").lower().split(";")
        desc[n] = d
    return desc


def identifier(value, namespace=""):
    text = chars(value).upper()
    if not text:
        return ""
    if namespace and text.isdigit():
        text = namespace + " " + text
    if re.fullmatch(r"(TIC|KIC|EPIC|HIP|HD|GAIA\s*DR[123]|GAIA\s*EDR3)[\s-]*\d+", text):
        return re.sub(r"[\s-]+", "", text)
    # Never equate identifiers by removing declination signs or catalog prefixes.
    return " ".join(text.split()) if re.search(r"[A-Z]", text) else ""


def target_ids(target):
    values = [
        target.get(k)
        for k in (
            "catalog_id",
            "target_name",
            "name",
            "id",
            "target_id",
            "archive_object_id",
        )
    ]
    for k in ("aliases", "catalog_ids", "identifiers"):
        more = target.get(k) or []
        if isinstance(more, dict):
            values.extend(identifier(v, str(ns).upper()) for ns, v in more.items())
        elif isinstance(more, (tuple, list, set)):
            values.extend(v for v in more if isinstance(v, (str, int)))
        elif isinstance(more, str):
            values.append(more)
    return {identifier(v) for v in values if v is not None} - {""}


IDCOLS = {
    "object": "",
    "objectid": "",
    "sourceid": "",
    "srcid": "",
    "objid": "",
    "targetname": "",
    "target": "",
    "simbadname": "",
    "targetid": "",
    "star": "",
    "name": "",
    "tic": "TIC",
    "ticid": "TIC",
    "kic": "KIC",
    "kicid": "KIC",
    "keplerid": "KIC",
    "epic": "EPIC",
    "epicid": "EPIC",
    "hip": "HIP",
    "hd": "HD",
    "gaiadr2": "GAIA DR2",
    "gaiadr3": "GAIA DR3",
}


def direction_for(target):
    try:
        return SkyCoord(
            float(target["ra"]) * u.deg, float(target["dec"]) * u.deg, frame="icrs"
        )
    except (KeyError, ValueError, TypeError):
        raise Review("Target lacks a valid ICRS direction") from None


def attribution(table, d, meta, target):
    ids = target_ids(target)
    colids = [
        (n, c.get("id_namespace") or IDCOLS.get(c["label"], ""))
        for n, c in d.items()
        if c["label"] in IDCOLS or c["ucd"][0] == "meta.id" and "meta.main" in c["ucd"]
    ]
    if not len(table):
        raise Review("Empty table contains no source measurements")
    hits = np.zeros(len(table), dtype=bool)
    for n, namespace in colids:
        hits |= np.array([identifier(v, namespace) in ids for v in table[n]])
    fixed = [identifier(meta[k], ns) for k, ns in IDCOLS.items() if k in meta]
    fixed = {i for i in fixed if i}
    if fixed:
        # Multiple identifiers for the same star are normal. An explicitly
        # contradictory identity in a shared catalog namespace is decisive.
        for x in fixed:
            ns = re.match(r"^(TIC|KIC|EPIC|HIP|HD|GAIADR[123])(?=\d)", x)
            if ns and x not in ids and any(y.startswith(ns[0]) for y in ids):
                raise Review(
                    "File target identifier contradicts requested catalog identity"
                )
    # A catalog ID and an incompatible product astrometric position warrant
    # review, even when the requested name appears elsewhere in the header.
    if (
        fixed & ids
        and all(k in meta for k in ("raobj", "decobj"))
        and {"ra", "dec"} <= target.keys()
    ):
        pos = SkyCoord(float(meta["raobj"]) * u.deg, float(meta["decobj"]) * u.deg)
        if pos.separation(direction_for(target)).arcsec > 10:
            raise Review(
                "Product astrometry conflicts with the matched source identity"
            )
    if np.any(hits):
        return hits, "matching per-measurement source identifier"
    if not colids and fixed & ids:
        return np.ones(len(table), bool), "matching product source identifier"
    # Only positions attached to individual source measurements qualify.
    ra = next(
        (
            n
            for n, c in d.items()
            if c["label"] in {"raicrs", "raj2000"} or c["ucd"][0] == "pos.eq.ra"
        ),
        None,
    )
    dec = next(
        (
            n
            for n, c in d.items()
            if c["label"] in {"deicrs", "dej2000", "decicrs", "decj2000"}
            or c["ucd"][0] == "pos.eq.dec"
        ),
        None,
    )
    if not ra or not dec:
        raise Review(
            "No verified source ID or individual-source ICRS position; a footprint alone cannot identify the star"
        )
    frame = key(meta.get("radesys", meta.get("coosys", "")))
    if frame != "icrs" and not all(
        "icrs" in d[n]["label"] or key(d[n].get("coordinate_system", "")) == "icrs"
        for n in (ra, dec)
    ):
        raise Review(
            "Individual-source coordinate frame is unspecified or needs epoch transformation"
        )
    if any(
        target.get(k) not in (None, 0, "0")
        for k in ("pmra", "pmdec", "pm_ra", "pm_dec")
    ):
        raise Review(
            "Position-only attribution for proper-motion target needs epoch propagation"
        )
    src = SkyCoord(
        number_column(table[ra]) * col_unit(d[ra].get("unit")),
        number_column(table[dec]) * col_unit(d[dec].get("unit")),
        frame="icrs",
    )
    sep = src.separation(direction_for(target)).arcsec
    hits = sep <= 0.5
    if not hits.any():
        raise Review("No individual source lies within 0.5 arcsec of the target")
    # Resolve distinct archive IDs, even when one has no catalog namespace in
    # common with the search target. Multiple objects in the beam are ambiguous.
    beam = float(meta.get("sresolution") or 0.0)
    if not np.isfinite(beam) or beam <= 0:
        raise Review(
            "Position-only source identity requires a published angular resolution"
        )
    beam = max(0.5, beam)
    nearby = sep <= beam
    if not colids or any(
        len(set(strings(table[n])[nearby]) - {""}) != 1 for n, _ in colids
    ):
        raise Review(
            "Position-only crossmatch needs a single distinct publisher source in the resolution element"
        )
    if np.any(nearby & ~hits):
        raise Review(
            "Source positions within the beam require a positional or blending review"
        )
    for n, ns in colids:
        for name in {identifier(v, ns) for v in table[n][hits]}:
            prefix = re.match(r"^(TIC|KIC|EPIC|HIP|HD|GAIADR[123])(?=\d)", name)
            if prefix and name not in ids and any(i.startswith(prefix[0]) for i in ids):
                raise Review("Nearby source has a conflicting catalog identity")
    return hits, "single publisher source; ICRS positions within 0.5 arcsec"


TIME_LABELS = {
    "time",
    "jd",
    "mjd",
    "bjd",
    "bjdtdb",
    "jdtdb",
    "mjdtdb",
    "mjdutc",
    "jdutc",
    "hjd",
    "hjdutc",
    "dateobs",
    "timestamp",
    "bkjd",
    "btjd",
}


def time_coordinate(table, desc, meta, target):
    times = [
        n
        for n, c in desc.items()
        if c["label"] in TIME_LABELS or c["ucd"][0] == "time.epoch"
    ]
    # Prefer a publisher's explicitly barycentric column when both observatory
    # and corrected times are supplied.
    preferred = [n for n in times if desc[n]["label"] == "bjdtdb"]
    if len(preferred or times) != 1:
        raise Review("A unique per-observation time coordinate is required")
    n = (preferred or times)[0]
    col = desc[n]
    label = col["label"]
    description = str(col.get("description", "")).lower()
    if re.search(
        r"\b(probably|possibly|assum(?:e|ed)|unknown|uncertain)\b", description
    ):
        raise Review("Publisher describes the time convention as uncertain")
    if label == "bjd" and (
        "barycentric dynamical time" in description
        or re.search(r"(?:\btdb\b|bjd[_ -]tdb)", description)
    ):
        label = "bjdtdb"
    scale = key(
        col.get("timescale") or meta.get("timescale") or meta.get("timesys") or ""
    )
    position = key(
        col.get("refposition")
        or meta.get("timereferenceposition")
        or meta.get("refposition")
        or meta.get("trefpos")
        or meta.get("timeref")
        or ""
    )
    if scale == "unknown":
        scale = ""
    if label.endswith(("tdb", "utc")):
        declared = label[-3:]
        if scale and scale != declared:
            raise Review("Timestamp label and declared time scale disagree")
        scale = declared
    if label.startswith("bjd"):
        if position and position not in {
            "barycenter",
            "barycentre",
            "barycentric",
            "solarsystem",
        }:
            raise Review("Barycentric timestamp label contradicts reference position")
        position = "barycenter"
    if not scale or not position:
        raise Review(
            "Time scale and reference position must both be explicitly declared"
        )
    if label.startswith("hjd") or position in {
        "heliocenter",
        "heliocentre",
        "heliocentric",
    }:
        raise Review("Heliocentric timestamps need a source-specific timing conversion")
    unit = (
        col.get("unit")
        or meta.get("timeunit")
        or ("d" if label in TIME_LABELS - {"time", "dateobs", "timestamp"} else None)
    )
    origin = col.get("timeorigin")
    if origin is None:
        origin = meta.get("timeoriginjd", meta.get("timeorigin"))
    # CDS often carries an explicit additive origin in the field description
    # instead of TIMESYS, e.g. "BJD_TDB-2400000". Never infer it from the values.
    offset = re.search(
        r"\b(?:bjd(?:[_ ]?tdb)?|jd)\s*[-−]\s*(\d+(?:\.\d+)?)", description
    )
    if offset:
        if (
            origin is not None
            and str(origin).lower() not in {"jd-origin", "mjd-origin"}
            and float(origin) != float(offset[1])
        ):
            raise Review("Conflicting archive time origins")
        origin = float(offset[1])
    fmt = key(meta.get("timeformat", ""))
    if origin is not None:
        if str(origin).lower() in {"jd-origin", "mjd-origin"}:
            origin = 0 if str(origin).lower() == "jd-origin" else 2400000.5
        origin = float(origin)
    else:
        for base, offset in (("bjdref", 0), ("jdref", 0), ("mjdref", 2400000.5)):
            if base in meta or base + "i" in meta:
                origin = (
                    float(meta.get(base, meta.get(base + "i", 0)))
                    + float(meta.get(base + "f", 0))
                    + offset
                )
                break
    if origin is None and (
        label.startswith(("mjd", "bjd", "jd")) or fmt in {"jd", "mjd", "bjd"}
    ):
        origin = 2400000.5 if label.startswith("mjd") or fmt == "mjd" else 0.0
    values = number_column(table[n])
    if origin is None or unit is None:
        raise Review("Numeric time coordinate lacks a Julian-date origin or time unit")
    try:
        time_unit = col_unit(unit)
        if not time_unit.is_equivalent(u.d) and meta.get("timeunit"):
            time_unit = col_unit(meta["timeunit"])
    except Review:
        time_unit = col_unit(meta.get("timeunit"))
    jd = (values * time_unit).to_value(u.day) + origin
    if "timezero" in meta:
        jd += (float(meta["timezero"]) * col_unit(meta.get("timeunit", unit))).to_value(
            u.day
        )
    exposure = None
    if meta.get("timepixr") is not None and float(meta["timepixr"]) != 0.5:
        # TIMEDEL relates to the width of the bin, not total detector exposure.
        if not meta.get("timedel"):
            raise Review("Non-midpoint timestamps require a published bin width")
        jd += (0.5 - float(meta["timepixr"])) * (
            float(meta["timedel"]) * col_unit(meta.get("timeunit", unit))
        ).to_value(u.day)
    # XPOSURE and EXPOSURE can be integrated over the full HDU. Use an
    # explicit per-datum exposure column only if its duration is uniform.
    for name, desc_col in desc.items():
        if desc_col["label"] in {
            "exptime",
            "integrationtime",
            "exposuretime",
        } and desc_col.get("unit"):
            exp = (number_column(table[name]) * col_unit(desc_col["unit"])).to_value(
                u.day
            )
            if np.all(np.isfinite(exp)) and np.all(exp > 0) and np.all(exp == exp[0]):
                exposure = float(exp[0])
            break
    valid = np.isfinite(jd) & (jd > 2e6) & (jd < 3e6)
    out = np.full(len(jd), np.nan)
    if not valid.any():
        raise Review("No finite absolute epochs in the supported Julian-date range")
    if scale not in {"tdb", "tai", "tt", "utc", "tcb", "tcg"}:
        raise Review("Time scale requires a specialist conversion")
    with iers.conf.set_temp("auto_download", False):
        if position in {"barycenter", "barycentre", "barycentric", "solarsystem"}:
            out[valid] = Time(jd[valid], format="jd", scale=scale).tdb.jd
        else:
            if position in {"geocenter", "geocentre", "geocentric"}:
                site = EarthLocation.from_geocentric(0 * u.m, 0 * u.m, 0 * u.m)
            elif position in {
                "topocenter",
                "topocentre",
                "topocentric",
                "local",
                "observatory",
            } and all("obsgeo" + a in meta for a in "xyz"):
                site = EarthLocation.from_geocentric(
                    *(float(meta["obsgeo" + a]) * u.m for a in "xyz")
                )
            elif position in {
                "topocenter",
                "topocentre",
                "topocentric",
                "local",
                "observatory",
            } and all("obsgeo" + a in meta for a in "lbh"):
                site = EarthLocation.from_geodetic(
                    float(meta["obsgeol"]) * u.deg,
                    float(meta["obsgeob"]) * u.deg,
                    float(meta["obsgeoh"]) * u.m,
                )
            else:
                raise Review(
                    "Time conversion requires identified observing location or spacecraft ephemeris"
                )
            when = Time(jd[valid], format="jd", scale=scale, location=site)
            out[valid] = (
                when.tdb
                + when.light_travel_time(direction_for(target), kind="barycentric")
            ).jd
    return out, f"{n}: {scale.upper()} at {position} to BJD_TDB", exposure


VEL = {
    "rv",
    "rvel",
    "vrad",
    "radialvelocity",
    "barycentricrv",
    "rvkms",
    "rvms",
    "vradkms",
    "vradms",
}
FLUX = {
    "flux",
    "pdcsapflux",
    "sapflux",
    "kspsapflux",
    "relativeflux",
    "normalizedflux",
    "fluxdensity",
    "fnu",
    "fphot",
    "fluxjy",
    "fluxmjy",
}
MAG = {"mag", "magnitude", "differentialmagnitude", "relativemagnitude"}


def quantity(c):
    label = c["label"]
    primary = c["ucd"][0]
    if primary.startswith(("stat.", "meta.", "arith.", "instr.", "src.")):
        return None
    if (
        any(
            x in label
            for x in (
                "model",
                "fitted",
                "predicted",
                "background",
                "bkg",
                "residual",
                "upperlimit",
                "template",
            )
        )
        or "meta.modelled" in c["ucd"]
    ):
        return None
    if label in VEL or primary.startswith("spect.dopplerveloc"):
        return "radial_velocity"
    if (
        label in MAG
        or re.fullmatch(r"[ugrizyvbwjhk]mag", label)
        or primary in {"phot.mag", "phot.mag.diff"}
    ):
        return "magnitude"
    if label in FLUX or primary in {"phot.flux", "phot.flux.density", "phot.count"}:
        return "flux"
    return None


def uncertainty(desc, n):
    label = desc[n]["label"]
    # Preserve distinguishing prefixes and band names (e_gmag vs e_rmag).
    names = {label + s for s in ("err", "error", "sigma", "uncertainty")} | {
        p + label for p in ("e", "err", "error", "sigma")
    }
    candidates = [a for a, v in desc.items() if a != n and v["label"] in names]
    if not candidates:
        sig = set(desc[n]["ucd"]) - {"", "meta.main"}
        candidates = [
            a
            for a, v in desc.items()
            if v["ucd"][0] == "stat.error" and sig and sig.issubset(v["ucd"])
        ]
    if len(candidates) != 1:
        raise Review(f"{n} lacks a uniquely matched per-measurement uncertainty")
    return candidates[0]


def measurement_unit(c, kind):
    if c.get("unit"):
        return col_unit(c["unit"])
    label = c["label"]
    if kind == "magnitude" and label in MAG | {f"{b}mag" for b in "ugrizyvbwjhk"}:
        return u.mag
    if kind == "radial_velocity" and label.endswith(("kms", "ms")):
        return u.km / u.s if label.endswith("kms") else u.m / u.s
    if label in {"relativeflux", "normalizedflux"} or (
        kind == "flux"
        and "arith.ratio" in c["ucd"]
        and c["ucd"][0].startswith("phot.flux")
    ):
        return u.dimensionless_unscaled
    if label in {"fluxjy", "fluxmjy"}:
        return u.Jy if label == "fluxjy" else u.mJy
    raise Review(f"{label} lacks a declared measurement unit")


def quality_mask(table, desc, meta, measurement):
    ok = np.ones(len(table), bool)
    used = []
    for n, c in desc.items():
        label = c["label"]
        good = meta.get("qualitygood")
        # FITS standard does not define QUALITY semantics globally. Only known
        # bitmasks, or an explicit publisher-supplied good value, are decoded.
        if (
            label in {"sapquality", "catflags"}
            or label == "quality"
            and key(meta.get("telescop", "")) in {"tess", "kepler", "k2"}
        ):
            good = 0 if good is None else good
        if (
            label
            in {
                "sapquality",
                "catflags",
                "quality",
                "qual",
                "qualityflag",
                "flag",
                "flags",
                "qflag",
            }
            or "meta.code.qual" in c["ucd"]
        ):
            if good is None:
                raise Review(f"Publisher quality convention for {n} is missing")
            ok &= strings(table[n]) == chars(good)
            used.append(n)
        if label in {"upperlimit", "isupperlimit", "islimit", "rejected", "saturated"}:
            ok &= np.isin(
                np.char.lower(strings(table[n])), ["false", "0", "no", "f", "n"]
            )
            used.append(n)
        if (
            n.lower().startswith(("l_", "lim_"))
            and key(n.split("_", 1)[1]) == measurement["label"]
        ):
            ok &= strings(table[n]) == ""
            used.append(n)
    return ok, used


def grouping(table, d, meta, c, kind):
    def labels(possible, default):
        cols = [n for n, v in d.items() if v["label"] in possible]
        if len(cols) > 1:
            raise Review("Multiple conflicting grouping columns")
        return (
            strings(table[cols[0]]) if cols else np.full(len(table), str(default or ""))
        )

    inst = labels(
        {
            "instrument",
            "instrume",
            "inst",
            "spectrograph",
            "instrumentname",
            "telcode",
            "telescope",
        },
        meta.get("instrume") or meta.get("instrumentname") or meta.get("instrument"),
    )
    if kind == "radial_velocity":
        frame = key(
            meta.get("specsys")
            or meta.get("velocityframe")
            or meta.get("rvframe")
            or ""
        )
        if (
            frame not in {"barycent", "barycenter", "barycentre", "barycentric"}
            and "barycentric" not in c["label"]
        ):
            raise Review(
                "Measured radial velocities need a declared barycentric spectral frame"
            )
        if not np.any(inst != ""):
            raise Review(
                "Radial velocities lack a named instrument for their zero point"
            )
        return inst, np.full(len(table), "RV")
    band = c.get("band") or next(
        (
            s
            for s in c["ucd"]
            if s.startswith("em.")
            and s not in {"em.opt", "em.ir", "em.radio", "em.x-ray", "em.uv"}
        ),
        "",
    )
    if not band and re.fullmatch(r"[ugrizyvbwjhk]mag", c["label"]):
        band = c.get("name", c["label"])[:-3]
    if not band:
        band = (
            meta.get("filter")
            or meta.get("passband")
            or meta.get("band")
            or meta.get("bandpass")
        )
    if not band and meta.get("emmin") and meta.get("emmax"):
        lo, hi = float(meta["emmin"]), float(meta["emmax"])
        if 0 < lo < hi:
            band = f"{lo:g}–{hi:g} m"
    bands = labels(
        {"filter", "passband", "band", "filtername", "bandpass", "filt", "flt"}, band
    )
    if not np.any(bands != ""):
        raise Review("Photometry lacks an identified passband")
    return inst, bands


def read_measurement(
    table, d, meta, n, t, mask, identity, archive_id, digest, timing, exposure
):
    c = d[n]
    kind = quantity(c)
    err = uncertainty(d, n)
    un = measurement_unit(c, kind)
    if not d[err].get("unit") and not d[err]["label"] in {
        pre + c["label"] for pre in ("e", "err", "sigma", "error")
    } | {c["label"] + s for s in ("err", "error", "sigma", "uncertainty")}:
        raise Review(f"{err} has no declared unit")
    eu = col_unit(d[err]["unit"]) if d[err].get("unit") else un
    dest = (
        u.m / u.s if kind == "radial_velocity" else u.mag if kind == "magnitude" else un
    )
    if kind == "flux" and not (
        un in {u.dimensionless_unscaled, u.ct, u.electron, u.photon}
        or any(
            un.is_equivalent(unit)
            for unit in [
                u.Jy,
                u.W / u.m**2,
                u.W / u.m**3,
                u.ct / u.s,
                u.electron / u.s,
                u.photon / u.s,
                u.photon / u.m**2 / u.s,
            ]
        )
    ):
        raise Review(f"Linear flux unit {un} requires calibration")
    v = (number_column(table[n]) * un).to_value(dest)
    e = (number_column(table[err]) * eu).to_value(dest)
    qm, quality = quality_mask(table, d, meta, c)
    valid = mask & qm & np.isfinite(t) & np.isfinite(v) & np.isfinite(e) & (e > 0)
    inst, bands = grouping(table, d, meta, c, kind)
    valid &= bands != ""
    if kind == "radial_velocity":
        valid &= inst != ""
    results = []
    for instrument, band in sorted(set(zip(inst[valid], bands[valid]))):
        rows = np.flatnonzero(valid & (inst == instrument) & (bands == band))
        # Keep only the most precise record for each repeated time within this
        # publisher, data reduction, instrument and filter.
        sorted_rows = rows[np.lexsort((e[rows], t[rows]))]
        unique = sorted_rows[np.r_[True, np.diff(t[sorted_rows]) != 0]]
        duplicates = len(rows) - len(unique)
        if len(unique) < 2:
            continue
        y, dy = v[unique], e[unique]
        if kind == "magnitude":
            y = 10 ** (-0.4 * (y - np.median(y)))
            dy = 0.4 * np.log(10.0) * y * dy
        elif kind == "flux":
            median = float(np.median(y))
            if median <= 0:
                raise Review("Linear flux lacks a positive normalization baseline")
            y, dy = y / median, dy / median
        finite = np.isfinite(y) & np.isfinite(dy) & (dy > 0)
        if kind != "radial_velocity":
            finite &= y > 0
        if np.count_nonzero(finite) < 2:
            continue
        unique = unique[finite]
        yy, ee = y[finite], dy[finite]
        header = {
            "type": "radial_velocity" if kind == "radial_velocity" else "photometry",
            "header_target": archive_id,
            "archive_object_id": archive_id,
            "attribution": identity,
            "band": str(band),
            "instrument": str(instrument),
            "segment": f"{instrument} {band}".strip(),
            "zero_point_group": f"{digest}/{n}/{instrument}/{band}",
            "rows_used": len(yy),
            "duplicate_rows": int(duplicates),
            "exposure_days": exposure,
            "time_provenance": timing,
            "time_format": "bjd_tdb",
            "value_column": n,
            "uncertainty_column": err,
            "input_unit": str(un),
            "unit": "m/s" if kind == "radial_velocity" else "relative flux",
            "quality_columns": quality,
            "source_sha256": digest,
        }
        results.append({"series": (t[unique], yy, ee, None), "header": header})
    if not results:
        raise Review(
            f"{n} has fewer than two distinct usable epochs in any instrument/passband"
        )
    return results


def inspect_product(
    path, observation, target, *, buffer_bytes=None, selected_rows=None, chunk_rows=None
):
    """Classify a local asset. Returned NumPy arrays contain per-datum formal errors.

    Coverage bounds, a URL, and expected_target are never evidence that individual
    measurements belong to this star. Metadata must reflect archive declarations.
    """
    result = {
        "status": "specialist_followup",
        "type": None,
        "series": [],
        "reasons": [],
        "source_sha256": None,
    }
    try:
        buffer_bytes = int(
            buffer_bytes
            if buffer_bytes is not None
            else os.environ.get("EXOPLANET_VO_BUFFER_BYTES", DEFAULT_BUFFER_BYTES)
        )
        selected_rows = int(
            selected_rows
            if selected_rows is not None
            else os.environ.get("EXOPLANET_VO_SELECTED_ROWS", DEFAULT_SELECTED_ROWS)
        )
        chunk_rows = int(
            chunk_rows
            if chunk_rows is not None
            else os.environ.get("EXOPLANET_VO_CHUNK_ROWS", DEFAULT_CHUNK_ROWS)
        )
        if min(buffer_bytes, selected_rows, chunk_rows) < 1:
            raise Review("VO reader memory budgets must be positive")
        # Hash full original bytes without materializing the product in memory.
        with Path(path).open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
            result["source_sha256"] = digest
        obs = fields(observation)
        for table_no, (table, published, spec) in enumerate(
            get_tables(
                path, observation, target, buffer_bytes, selected_rows, chunk_rows
            ),
            1,
        ):
            d = descriptor(table, spec, observation)
            columns = [n for n, c in d.items() if quantity(c)]
            if not columns:
                continue
            meta = {**obs, **published}
            try:
                # External archive observation names are evidence about the
                # pointing only. Use *in-file* identifiers for attribution.
                mask, method = attribution(
                    table,
                    d,
                    {
                        **{
                            k: meta[k]
                            for k in ("sresolution", "radesys", "coosys")
                            if k in meta
                        },
                        **published,
                    },
                    target,
                )
                if np.count_nonzero(mask) > selected_rows:
                    raise Review(
                        f"Target exceeds {selected_rows} selected rows. Increase EXOPLANET_VO_SELECTED_ROWS; no truncated series was analyzed"
                    )
                t, timing, exposure = time_coordinate(table, d, meta, target)
            except (ValueError, TypeError, KeyError) as exc:
                result["reasons"].append(f"Table {table_no}: {exc}")
                continue
            archive_id = next(
                (
                    chars(table[n][np.flatnonzero(mask)[0]])
                    for n, c in d.items()
                    if c["label"] in IDCOLS and chars(table[n][np.flatnonzero(mask)[0]])
                ),
                None,
            )
            if not archive_id:
                archive_id = next(
                    (
                        chars(published[k])
                        for k in IDCOLS
                        if k in published and chars(published[k])
                    ),
                    None,
                ) or chars(target.get("catalog_id") or target.get("name"))
            # Instrument-specific calibrated and uncorrected versions of the same
            # samples must not contribute twice to the evidence.
            if any(d[n]["label"] == "pdcsapflux" for n in columns):
                columns = [n for n in columns if d[n]["label"] != "sapflux"]
            for n in columns:
                try:
                    result["series"].extend(
                        read_measurement(
                            table,
                            d,
                            meta,
                            n,
                            t,
                            mask,
                            method,
                            archive_id,
                            digest,
                            timing,
                            exposure,
                        )
                    )
                except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
                    result["reasons"].append(f"Table {table_no}, {n}: {exc}")
        if not result["series"] and not result["reasons"]:
            raise Review(
                "No supported sampled photometry or measured radial velocities"
            )
    except Exception as exc:  # noqa: BLE001 — retain errors thrown by external format readers
        # Archive clients must retain inaccurate, malformed, incomplete or
        # unsupported inputs in the specialist queue rather than losing them.
        result["reasons"].append(str(exc) or type(exc).__name__)
    if result["series"]:
        result["status"] = "partial" if result["reasons"] else "accepted"
        types = {s["header"]["type"] for s in result["series"]}
        result["type"] = next(iter(types)) if len(types) == 1 else "mixed"
    result["reasons"] = list(dict.fromkeys(result["reasons"]))
    return result
