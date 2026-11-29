"""Fit a two-intercept low-redshift distance ladder and repeat with a redshift cut."""

import io
import math
from collections import deque
from itertools import islice

from pinned_input import input_directory, read_input, report


RELEASE = (
    "https://raw.githubusercontent.com/PantheonPlusSH0ES/DataRelease/"
    "c447f0fea703fcd0fff57de5000947b5ca81286b/Pantheon%2B_Data/4_DISTANCES_AND_COVAR/"
)


def selected_covariance(raw, count, indices):
    """Read the release's row-major stream, retaining only the selected submatrix."""
    stream = io.BytesIO(raw)
    if int(stream.readline()) != count:
        raise ValueError("Distance table and covariance have different sizes")
    keep = set(indices)
    matrix = []
    for row in range(count):
        entries = islice(stream, count)
        if row in keep:
            values = list(entries)
            matrix.append([float(values[column]) for column in indices])
        else:
            deque(entries, maxlen=0)
    if stream.read().strip():
        raise ValueError("Unexpected trailing covariance entries")
    # The decimal release differs by up to 3e-8 mag² across matching entries.
    for i, row in enumerate(matrix):
        for j in range(i):
            row[j] = matrix[j][i] = (row[j] + matrix[j][i]) / 2
    return matrix


def reference_modulus(row):
    # Flat LCDM, Omega_m=0.3, H0=70 km/s/Mpc. The radial integral uses the
    # flow-corrected zHD; (1+zHEL) converts comoving to luminosity distance.
    z = float(row["zHD"])
    dz = z / 32
    def inverse_e(i):
        return 1 / math.sqrt(0.3 * (1 + i * dz) ** 3 + 0.7)
    integral = dz / 3 * (inverse_e(0) + inverse_e(32) + sum(
        (4 if i % 2 else 2) * inverse_e(i) for i in range(1, 32)
    ))
    distance_mpc = (1 + float(row["zHEL"])) * (299792.458 / 70) * integral
    return 25 + 5 * math.log10(distance_mpc)


def whiten(covariance, columns):
    """Cholesky-factor C and solve Lx=b for each design column and the observations."""
    lower = []
    for i, row in enumerate(covariance):
        current = []
        for j in range(i):
            prev = lower[j]
            current.append((row[j] - sum(a * b for a, b in zip(current, prev))) / prev[j])
        current.append(math.sqrt(row[i] - sum(a * a for a in current)))
        lower.append(current)
    whitened = []
    for values in columns:
        result = []
        for i, row in enumerate(lower):
            result.append((values[i] - sum(a * b for a, b in zip(row, result))) / row[i])
        whitened.append(result)
    return whitened


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def fit(rows, covariance, min_flow_redshift):
    indices = [i for i, r in enumerate(rows)
               if r["IS_CALIBRATOR"] == "1" or float(r["zHD"]) >= min_flow_redshift]
    sample = [rows[i] for i in indices]
    submatrix = [[covariance[i][j] for j in indices] for i in indices]
    flow = [int(r["IS_CALIBRATOR"] != "1") for r in sample]
    y = [float(r["m_b_corr"]) - (reference_modulus(r) if f else float(r["CEPH_DIST"]))
         for r, f in zip(sample, flow)]
    # m_b - mu_ref = M_B + is_flow * delta, delta = -5 log10(H0/70).
    one, f, wy = whiten(submatrix, [[1] * len(y), flow, y])
    aa, ab, bb = dot(one, one), dot(one, f), dot(f, f)
    ay, by = dot(one, wy), dot(f, wy)
    det = aa * bb - ab * ab
    absolute_magnitude = (bb * ay - ab * by) / det
    delta = (aa * by - ab * ay) / det
    delta_variance = aa / det
    h0 = 70 * 10 ** (-delta / 5)
    return {
        "calibrator_light_curves": len(flow) - sum(flow), "flow_light_curves": sum(flow),
        "unique_supernovae": len({r["CID"] for r in sample}),
        "absolute_magnitude_mag": absolute_magnitude, "flow_offset_mag": delta,
        "flow_offset_variance_mag2": delta_variance, "H0_km_s_Mpc": h0,
        "H0_linearized_standard_error_km_s_Mpc": h0 * math.log(10) / 5 * math.sqrt(delta_variance),
    }


def main():
    directory = input_directory(__doc__)
    table, table_source = read_input(
        "Pantheon+SH0ES.dat", RELEASE + "Pantheon%2BSH0ES.dat",
        "1cb0fc379ef066afdc2ffd1857681cc478024570d8a3eba284fb645775198cf8", 579283, directory,
    )
    cov, cov_source = read_input(
        "Pantheon+SH0ES_STAT+SYS.cov", RELEASE + "Pantheon%2BSH0ES_STAT%2BSYS.cov",
        "abf806d966485e64afdb359c87bffc0ecc00d05eff0a31ced66f247385df0fdc", 33284960, directory,
    )
    lines = table.decode("utf-8").splitlines()
    header = lines[0].split()
    rows = [dict(zip(header, line.split())) for line in lines[1:]]
    selected = [i for i, row in enumerate(rows)
                if row["IS_CALIBRATOR"] == "1" or row["USED_IN_SH0ES_HF"] == "1"]
    covariance = selected_covariance(cov, len(rows), selected)
    sample = [rows[i] for i in selected]
    baseline = fit(sample, covariance, 0)
    cut = fit(sample, covariance, 0.04)
    # In nested GLS with the same known covariance/model, Cov(full,subset)=Var(full).
    # Work in delta (linear in the observed magnitudes), not transformed H0.
    paired_variance = cut["flow_offset_variance_mag2"] - baseline["flow_offset_variance_mag2"]
    report({
        "problem": "PH-001", "inputs": [table_source, cov_source],
        "model": "Flat LCDM with Omega_m=0.3, fixed release light-curve corrections and Cepheid moduli; generalized least squares using the symmetrized STAT+SYS covariance submatrix.",
        "baseline_selection": "IS_CALIBRATOR=1 or USED_IN_SH0ES_HF=1", "baseline": baseline,
        "perturbation": "Keep all calibrators; additionally require zHD >= 0.04 for Hubble-flow rows.",
        "perturbed": cut,
        "paired_change": {
            "H0_km_s_Mpc": cut["H0_km_s_Mpc"] - baseline["H0_km_s_Mpc"],
            "flow_offset_mag": cut["flow_offset_mag"] - baseline["flow_offset_mag"],
            "flow_offset_standard_error_mag": math.sqrt(paired_variance),
        },
        "scope": "A conditional redshift-selection check. The released Cepheid calibration is held fixed. Assessing the full distance ladder also requires its stellar calibration model and additional systematic variants.",
    })


if __name__ == "__main__":
    main()
