"""Apply the supported FEROS reduction when a stellar inventory finds original spectra."""

import hashlib
import json
import tempfile
from pathlib import Path

import spectrum_velocities as feros


def reduce_discovered(found, target, cache, *, limited=False):
    records = [r for r, _ in found if r.get("status") != "inaccessible"]
    groups = feros.originals(records)
    if not groups:
        return None
    state = {
        "source": "GAVO FEROS",
        "data_url": next(iter(groups)),
        "original_spectra": len(groups),
        "method": "FEROS differential velocities",
    }
    if limited or len(groups) < 4:
        return {
            **state,
            "status": "needs_reduction",
            "detail": "A bounded product or byte budget applies."
            if limited
            else "Fewer than four distinct exposures.",
        }
    name = str(target.get("name") or target["id"])
    aliases = [
        s
        for s in [target.get("catalog_id"), *(target.get("aliases") or [])]
        if isinstance(s, str) and s.strip()
    ]
    base = (
        Path(cache)
        / "feros-reductions"
        / hashlib.sha256(str(target["id"]).encode()).hexdigest()[:24]
    )
    base.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(dir=base))
    try:
        urls = {u for variants in groups.values() for u in variants}
        matched = [r for r in records if r.get("url") in urls]
        summary = feros.reduce(
            matched,
            name,
            aliases,
            float(target["ra"]),
            float(target["dec"]),
            output,
            cache,
        )
        path = next(output.glob("*-velocities.json"))
        result = json.loads(path.read_text())
    except (ValueError, OSError, KeyError, TypeError) as e:
        return {**state, "status": "needs_reduction", "detail": str(e)}
    measured = {r["url"]: r for r in result["measurements"]}
    for row in records:
        m = measured.get(row.get("url"))
        if m is None:
            continue
        row.update(
            status="analyzed",
            sha256=m["sha256"],
            method=summary["method"],
            identity={
                "basis": "identifier",
                "value": "FITS target %s and pointing checked." % m["fits_target"],
            },
            note="Differential velocity %.2f m/s. %s"
            % (
                m["telluric_anchored_ms"],
                "Included in nightly search."
                if m["eligible_for_screen"]
                else "Excluded from nightly search.",
            ),
        )
    return {
        **state,
        "status": "screened"
        if summary["diagnostic_periodogram"].get("fit")
        else "measured",
        "measured_exposures": summary["measured_exposures"],
        "screened_exposures": summary["screened_exposures"],
        "nightly_velocities": result["independent_nights"],
        "diagnostic_periodogram": summary["diagnostic_periodogram"],
        "exclusions": result["excluded"],
        "local_exposure_report": str(path),
        "reference_sha256": summary["reference_sha256"],
    }
