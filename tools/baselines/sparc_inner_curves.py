"""Measure inner rotation-curve residuals for SPARC galaxies in one outer-speed band."""

import math
from collections import defaultdict
from statistics import median

from pinned_input import input_directory, read_input, report


ROOT = "https://astroweb.case.edu/SPARC/"
KPC_IN_METRES = 3.085677581491367e19
DISK_ML = (0.4, 0.5, 0.6)
BULGE_ML = 0.7
ACCELERATION_SCALE = 1.20e-10


def table_rows(data):
    """Both MRT files mark the end of column notes with a final dashed line."""
    lines = data.decode("ascii").splitlines()
    end_of_notes = max(i for i, line in enumerate(lines) if line.startswith("-----"))
    return [line.split() for line in lines[end_of_notes + 1:] if line.strip()]


def residuals(radius, observed_speed, gas, disk, bulge):
    # Signed component squares retain outward contributions of e.g. a gas ring.
    scale = 1e6 / (radius * KPC_IN_METRES)
    observed_acceleration = observed_speed ** 2 * scale
    result = []
    for ml in DISK_ML:
        baryonic = (gas * abs(gas) + ml * disk * abs(disk) + BULGE_ML * bulge * abs(bulge)) * scale
        if baryonic <= 0:
            return None  # Exclude the point in every variant to keep the samples paired.
        predicted = baryonic / -math.expm1(-math.sqrt(baryonic / ACCELERATION_SCALE))
        result.append(math.log10(observed_acceleration / predicted))
    return result


def main():
    directory = input_directory(__doc__)
    galaxies, galaxy_source = read_input(
        "SPARC_Lelli2016c.mrt", ROOT + "SPARC_Lelli2016c.mrt",
        "5aa0501f6b0d881fa579030e315e7b5b6ef561a5bd3a07472f9929c7e5728243", 28259, directory,
    )
    models, model_source = read_input(
        "MassModels_Lelli2016c.mrt", ROOT + "MassModels_Lelli2016c.mrt",
        "9108994b12cc401b94a1768beca61c53ec354779385c9c9cc571049f3043244c", 269518, directory,
    )
    selection = {}
    for row in table_rows(galaxies):
        vflat, inclination, quality = float(row[15]), float(row[5]), int(row[17])
        if 100 <= vflat <= 150 and inclination >= 30 and quality <= 2:
            selection[row[0]] = {
                "Vflat_km_s": vflat, "inclination_deg": inclination, "quality_flag": quality,
                "effective_surface_brightness_Lsun_pc2": float(row[10]),
            }
    points = defaultdict(list)
    for row in table_rows(models):
        galaxy = row[0]
        radius, observed, error, gas, disk, bulge = map(float, row[2:8])
        if galaxy in selection and 0 < radius <= 2 and 0 < error <= 0.1 * observed:
            value = residuals(radius, observed, gas, disk, bulge)
            if value is not None:
                points[galaxy].append(value)

    results = {}
    for galaxy, measurements in sorted(points.items()):
        if len(measurements) < 2:
            continue
        results[galaxy] = {
            **selection[galaxy], "inner_radii_count": len(measurements),
            "median_residual_dex_by_disk_ML": {
                str(ml): median(values) for ml, values in zip(DISK_ML, zip(*measurements))
            },
        }
    report({
        "problem": "PH-007", "inputs": [galaxy_source, model_source],
        "selection": "Table 1: Q<=2, inclination>=30 deg, 100<=Vflat<=150 km/s. Table 2: 0<R<=2 kpc, 0<e_Vobs/Vobs<=0.1, and positive g_bar in every variant; require at least two surviving radii per galaxy.",
        "outer_speed_candidates": len(selection), "galaxies_with_inner_coverage": len(results),
        "residual": "log10(g_obs/g_RAR), g_RAR = g_bar/[1-exp(-sqrt(g_bar/g_dagger))]",
        "g_dagger_m_s2": ACCELERATION_SCALE, "bulge_ML_Msun_Lsun": BULGE_ML,
        "disk_ML_Msun_Lsun": {"baseline": 0.5, "variants": [0.4, 0.6]},
        "per_galaxy": results,
        "equal_galaxy_median_dex_by_disk_ML": {
            str(ml): median(g["median_residual_dex_by_disk_ML"][str(ml)] for g in results.values())
            for ml in DISK_ML
        },
        "scope": "A matched-speed sample with nominal distances and inclinations. Each galaxy is weighted equally in the summary. Use galaxy-level holdouts and propagate shared distance, inclination and mass-to-light uncertainties before testing a population-level explanation.",
    })


if __name__ == "__main__":
    main()
