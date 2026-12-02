"""Apply correspondence analysis to rack-type and bicycle-size survey counts."""
from collections import Counter, defaultdict

import numpy as np


RACK_WIDTH = {"compact_post": 70, "angled_rail": 90, "standard_loop": 105, "cargo_bay": 165}
BIKE_SIZES = ("folding", "compact", "standard", "longtail", "wide_cargo")


def _aggregate(rows):
    counts, site_sizes = Counter(), defaultdict(Counter)
    clearance = {}
    observed = set()
    for row in rows:
        site, rack, size, survey = (row[key] for key in ("site", "rack_type", "bike_size", "survey"))
        if rack not in RACK_WIDTH or size not in BIKE_SIZES:
            raise ValueError("Rack type or bicycle size is outside the survey catalog.")
        key = site, rack, size, survey
        if key in observed:
            raise ValueError("Duplicate site, rack type, bicycle size and survey count.")
        observed.add(key)
        width = clearance.setdefault(site, row["available_width_cm"])
        if width != row["available_width_cm"]:
            raise ValueError(f"Site {site} has contradictory clearance readings.")
        counts[rack, size] += row["visits"]
        site_sizes[site][size] += row["visits"]
    return counts, site_sizes, clearance


def _decompose(counts, dimensions):
    matrix = np.array([[counts[rack, size] for size in BIKE_SIZES] for rack in RACK_WIDTH], dtype=float)
    if (matrix.sum(axis=0) == 0).any() or (matrix.sum(axis=1) == 0).any():
        raise ValueError("Every catalog rack type and bicycle size needs a positive survey count.")
    profiles = matrix / matrix.sum()
    row_mass, column_mass = profiles.sum(axis=1), profiles.sum(axis=0)
    independence = row_mass[:, None] * column_mass
    standardized = (profiles - independence) / np.sqrt(independence)
    left, spectrum, right = np.linalg.svd(standardized, full_matrices=False)
    if np.count_nonzero(spectrum > 1e-10) < dimensions:
        raise ValueError("The observed table has fewer independent associations than requested.")
    for index in range(dimensions):
        anchor = int(np.argmax(np.abs(left[:, index])))
        if left[anchor, index] < 0:
            left[:, index] *= -1
            right[index] *= -1
    low_rank = (left[:, :dimensions] * spectrum[:dimensions]) @ right[:dimensions]
    lift = low_rank / np.sqrt(independence)
    row_coordinates = left[:, :dimensions] * spectrum[:dimensions] / np.sqrt(row_mass[:, None])
    column_coordinates = right[:dimensions].T * spectrum[:dimensions] / np.sqrt(column_mass[:, None])
    inertia = spectrum ** 2
    return lift, row_coordinates, column_coordinates, inertia


def evaluate(rows, params):
    counts, site_sizes, clearance = _aggregate(rows)
    lift, rack_coords, size_coords, inertia = _decompose(counts, params.dimensions)
    records = []
    for site, sizes in sorted(site_sizes.items()):
        total = sizes.total()
        distribution = np.array([sizes[size] for size in BIKE_SIZES], dtype=float) / max(total, 1)
        priority_size = max(BIKE_SIZES, key=lambda size: sizes[size])
        for index, (rack, width) in enumerate(RACK_WIDTH.items()):
            score = float(lift[index] @ distribution)
            fits = width <= clearance[site]
            records.append({
                "id": f"{site}:{rack}", "site": site, "rack_type": rack, "target_size": priority_size,
                "association_lift": round(score, 8), "available_width_cm": clearance[site],
                "required_width_cm": width, "size_share": round(sizes[priority_size] / max(total, 1), 6),
                "site_visits": total, "fits_clearance": fits, "review": bool(not fits or total < 20 or score <= 0),
            })
    return {
        "metrics": {"retained_inertia_share": round(float(inertia[:params.dimensions].sum() / inertia.sum()), 8),
                    "total_inertia": round(float(inertia.sum()), 8)},
        "diagnostics": {"dimensions": params.dimensions, "survey_counts": sum(counts.values()),
                        "rack_principal_coordinates": dict(zip(RACK_WIDTH, rack_coords.round(8).tolist())),
                        "size_principal_coordinates": dict(zip(BIKE_SIZES, size_coords.round(8).tolist())),
                        "inertia_by_axis": inertia[:len(RACK_WIDTH) - 1].round(8).tolist()},
        "records": records,
    }
