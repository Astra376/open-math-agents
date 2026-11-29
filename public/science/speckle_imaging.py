"""Evaluate published SOAR/HRCam speckle contrast limits for a TIC host.

python science/speckle_imaging.py --tic 158623531 --filter I --output imaging.json
python science/speckle_imaging.py --index --output soar-targets.json
"""

import argparse
import hashlib
import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

SOURCE = "soar-tess-speckle"
TABLE = "https://content.cld.iop.org/journals/1538-3881/162/5/192/revision1/ajac17f6t1_mrt.txt"
DOI = "https://doi.org/10.3847/1538-3881/ac17f6"
PUBLISHED_SHA = "4afa44592d2c8bbe72b15c70f16d4d2685832e5e15ccc297a4d568b35677ea72"
LIMITATIONS = [
    "Limits apply to the SOAR/HRCam observation, filter and two tabulated radii. Intermediate radii require the full measured curve.",
    "The authors use a nominal 5-sigma sensitivity. Azimuthal coverage, injection completeness and detection probability are not supplied by this table.",
    "Flux bounds assume all light from the pair enters the aperture, a completely eclipsed contaminant, constant primary light and matching filter responses. A broad-band TESS depth needs color and aperture modeling.",
    "Published companions can dilute or produce an event. A single epoch does not establish common motion, a planetary companion, or the source of a transit.",
]


def table_data(cache):
    """Fetch a versioned journal table and cache the authenticated original bytes."""
    path = Path(cache) / (PUBLISHED_SHA + ".txt")
    if path.is_file():
        cached = path.read_bytes()
        if hashlib.sha256(cached).hexdigest() == PUBLISHED_SHA:
            return cached
    request = Request(
        TABLE, headers={"User-Agent": "OpenExoplanetAgents/speckle-imaging"}
    )
    with urlopen(request, timeout=25) as response:
        data = response.read(256 * 1024 + 1)
    if hashlib.sha256(data).hexdigest() != PUBLISHED_SHA:
        raise ValueError("The journal table no longer matches its published revision.")
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temporary = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return data


def number(line, start, stop):
    value = line[start - 1 : stop].strip()
    return float(value) if value else None


def records(data):
    digest = hashlib.sha256(data).hexdigest()
    if digest != PUBLISHED_SHA:
        raise ValueError(
            "Unexpected digest for the published machine-readable table; verify the journal revision."
        )
    rows = []
    for line in data.decode("ascii").splitlines():
        if not line[:5].strip().isdigit():
            continue
        tic, toi = int(line[6:15]), int(line[:5])
        rows.append(
            {
                "tic": tic,
                "toi": toi or None,
                "components": line[16:21].strip(),
                "ra_j2000_deg": number(line, 23, 31),
                "dec_j2000_deg": number(line, 33, 41),
                "filter": line[42],
                "epoch_decimal_year": number(line, 45, 52),
                "position_angle_deg": number(line, 54, 58),
                "tangential_error_mas": number(line, 60, 64),
                "separation_arcsec": number(line, 66, 70),
                "radial_error_mas": number(line, 72, 75),
                "delta_mag": number(line, 77, 79),
                "flag": line[80].strip() or None,
                "min_separation_arcsec": number(line, 83, 87),
                "contrasts": {0.15: number(line, 89, 92), 1.0: number(line, 94, 98)},
            }
        )
    return rows


def eclipse_bound(delta_mag):
    """Maximum fractional depth, in ppm, for a fully eclipsed secondary in a pair."""
    ratio = 10 ** (-0.4 * delta_mag)
    return 1e6 * ratio / (1 + ratio)


def angular_offset(row, position):
    ra, dec = map(math.radians, position)
    ra0, dec0 = map(math.radians, (row["ra_j2000_deg"], row["dec_j2000_deg"]))
    h = (
        math.sin((dec - dec0) / 2) ** 2
        + math.cos(dec) * math.cos(dec0) * math.sin((ra - ra0) / 2) ** 2
    )
    return math.degrees(2 * math.asin(math.sqrt(min(1, max(0, h))))) * 3600


def evaluate(
    rows,
    tic,
    band,
    separations,
    depth=None,
    depth_filter=None,
    position=None,
    max_offset=3.0,
):
    if band not in {"I", "y"} or not isinstance(tic, int) or tic <= 0:
        raise ValueError("Supply a positive TIC and the published filter I or y.")
    if not separations or any(not math.isfinite(s) or s <= 0 for s in separations):
        raise ValueError("Angular separations must be finite and positive.")
    if (
        (depth is None) != (depth_filter is None)
        or depth is not None
        and not 0 < depth < 1e6
    ):
        raise ValueError(
            "A trial depth requires its own filter and must lie in (0, 1000000) ppm."
        )
    if position is not None and not (
        0 <= position[0] < 360 and -90 <= position[1] <= 90 and 0 < max_offset <= 180
    ):
        raise ValueError("Invalid comparison coordinate or match radius.")
    target_rows = [r for r in rows if r["tic"] == tic]
    candidates = [r for r in target_rows if r["filter"] == band]
    observations, discarded = {}, []
    for r in candidates:
        sep = angular_offset(r, position) if position is not None else None
        if sep is not None and sep > max_offset:
            discarded.append(
                {
                    "epoch_decimal_year": r["epoch_decimal_year"],
                    "coordinate_offset_arcsec": sep,
                }
            )
            continue
        # A single observation can have several companion rows, with duplicated limits.
        key = (
            r["epoch_decimal_year"],
            r["ra_j2000_deg"],
            r["dec_j2000_deg"],
            r["min_separation_arcsec"],
            tuple(r["contrasts"].items()),
        )
        if key not in observations:
            limits = []
            for s in dict.fromkeys(separations):
                mag = r["contrasts"].get(s)
                entry = {"separation_arcsec": s}
                if mag is None:
                    entry["status"] = "no_tabulated_limit_at_radius"
                elif mag <= 0 or s < r["min_separation_arcsec"]:
                    entry["status"] = "no_usable_positive_contrast_limit"
                else:
                    bound = eclipse_bound(mag)
                    entry.update(
                        status="measured",
                        limiting_delta_mag=mag,
                        limiting_flux_ratio=10 ** (-0.4 * mag),
                        secondary_full_eclipse_at_limit_ppm=round(bound, 2),
                    )
                    if depth is not None:
                        entry["depth_comparison"] = (
                            "filter_conversion_required"
                            if depth_filter != band
                            else "sensitivity_reaches_required_contrast"
                            if depth >= bound
                            else "fainter_unresolved_blend_possible"
                        )
                limits.append(entry)
            observations[key] = {
                "epoch_decimal_year": r["epoch_decimal_year"],
                "ra_j2000_deg": r["ra_j2000_deg"],
                "dec_j2000_deg": r["dec_j2000_deg"],
                "coordinate_offset_arcsec": sep,
                "min_separation_arcsec": r["min_separation_arcsec"],
                "limits": limits,
                "companions": [],
                "flags": [],
            }
        obs = observations[key]
        if r["flag"] and r["flag"] not in obs["flags"]:
            obs["flags"].append(r["flag"])
        if r["separation_arcsec"] is not None:
            companion = {
                field: r[field]
                for field in (
                    "components",
                    "separation_arcsec",
                    "position_angle_deg",
                    "radial_error_mas",
                    "tangential_error_mas",
                    "delta_mag",
                    "flag",
                )
            }
            if r["delta_mag"] is not None:
                companion["pair_full_eclipse_ppm"] = round(
                    eclipse_bound(r["delta_mag"]), 2
                )
            obs["companions"].append(companion)
    return {
        "tic": tic,
        "toi_ids": sorted({r["toi"] for r in target_rows if r["toi"]}),
        "filter": band,
        "target_position_j2000_deg": position,
        "max_coordinate_offset_arcsec": max_offset if position is not None else None,
        "status": "measured"
        if any(
            entry["status"] == "measured"
            for obs in observations.values()
            for entry in obs["limits"]
        )
        else "requested_limits_unavailable"
        if observations
        else "position_mismatch"
        if discarded
        else "filter_not_observed"
        if target_rows
        else "tic_absent_from_table",
        "trial_depth_ppm": depth,
        "trial_depth_origin": "user-supplied scenario" if depth is not None else None,
        "trial_depth_filter": depth_filter,
        "observations": list(observations.values()),
        "coordinate_mismatches": discarded,
        "flag_meanings": {
            ":": "low signal-to-noise companion photometry",
            "q": "quadrant from shift-and-add imaging",
            "*": "photometry corrected for anisoplanatism",
        },
        "limitations": LIMITATIONS,
    }


def provenance(row_count):
    return {
        "table_url": TABLE,
        "publication": DOI,
        "table_id": "J/AJ/162/192/table1",
        "instrument": "SOAR/HRCam",
        "checked_at": datetime.now(UTC).isoformat(),
        "sha256": PUBLISHED_SHA,
        "row_count": row_count,
        "software_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }


def host_followup(target, catalog_ids, cache, *, index=None, fetch=table_data):
    # The positional TIC candidates in a survey inventory are intentionally excluded.
    aliases = [
        target.get("catalog_id"),
        target.get("name"),
        *target.get("aliases", []),
        *catalog_ids,
    ]
    hits = {
        int(m[1])
        for name in aliases
        if (m := re.fullmatch(r"TIC[ -]?([0-9]+)", str(name).strip(), re.IGNORECASE))
    }
    if len(hits) != 1:
        return {"status": "ambiguous_tic" if hits else "no_exact_tic"}
    tic = hits.pop()
    try:
        if index is None:
            index = json.loads(
                Path(__file__).with_name("soar-targets.json").read_text()
            )
        if index["provenance"]["sha256"] != PUBLISHED_SHA:
            raise ValueError(
                "Target index and published table have different revisions."
            )
        bands = [band for band, tics in index["tics_by_filter"].items() if tic in tics]
        if not bands:
            return {
                "status": "tic_absent_from_table",
                "tic": tic,
                "index_sha256_for_original_table": PUBLISHED_SHA,
            }
        rows = records(fetch(cache))
        results = [
            evaluate(
                rows, tic, band, [0.15, 1.0], position=[target["ra"], target["dec"]]
            )
            for band in bands
        ]
        return {
            "status": "measured"
            if any(r["status"] == "measured" for r in results)
            else "no_matched_limits",
            "source": SOURCE,
            "tic": tic,
            "bands": results,
            "provenance": provenance(len(rows)),
        }
    except (OSError, ValueError, KeyError) as e:
        return {
            "status": "unavailable",
            "source": SOURCE,
            "tic": tic,
            "reason": str(e)[:300],
        }


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--tic", type=int)
    mode.add_argument(
        "--index",
        action="store_true",
        help="List all published TIC identifiers for a catalog cross-match.",
    )
    p.add_argument("--filter", choices=["I", "y"], default="I")
    p.add_argument("--separation-arcsec", nargs="+", type=float, default=[0.15, 1.0])
    p.add_argument(
        "--depth-ppm", type=float, help="Conditional same-passband blend test."
    )
    p.add_argument(
        "--depth-filter", help="Actual filter of the supplied depth, e.g. I, y or TESS."
    )
    p.add_argument(
        "--position",
        nargs=2,
        type=float,
        metavar=("RA_J2000", "DEC_J2000"),
        help="Require published position to match, in degrees.",
    )
    p.add_argument("--max-offset-arcsec", type=float, default=3)
    p.add_argument("--cache", type=Path, default=Path("archive-cache"))
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    raw = table_data(args.cache)
    rows = records(raw)
    if args.index:
        result = {
            "tics_by_filter": {
                band: sorted({r["tic"] for r in rows if r["filter"] == band})
                for band in sorted({r["filter"] for r in rows})
            }
        }
    else:
        result = evaluate(
            rows,
            args.tic,
            args.filter,
            args.separation_arcsec,
            args.depth_ppm,
            args.depth_filter,
            args.position,
            args.max_offset_arcsec,
        )
    result.update(
        schema="soar-speckle/1",
        source=SOURCE,
        provenance=provenance(len(rows)),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
