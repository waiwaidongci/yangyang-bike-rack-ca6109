"""180 coded bicycle counts across six community sites and two survey days."""
from random import Random


def sample_rows():
    rng = Random(42016)
    sites = (
        ("library_lane", 95, (2.2, 2.0, 0.7, 0.35, 0.2)),
        ("hall_north", 120, (0.8, 0.8, 2.7, 0.7, 0.45)),
        ("market_west", 230, (0.36, 0.4, 0.9, 2.5, 2.6)),
        ("plaza_edge", 180, (0.57, 0.75, 1.0, 2.3, 2.0)),
        ("clinic_back", 102, (2.3, 1.8, 0.8, 0.5, 0.35)),
        ("studio_row", 149, (0.6, 0.85, 2.5, 0.67, 0.45)),
    )
    base = (
        ("compact_post", (15, 14, 4, 1, 1)),
        ("angled_rail", (7, 12, 10, 3, 3)),
        ("standard_loop", (3, 4, 22, 4, 2)),
        ("cargo_bay", (1, 2, 6, 16, 17)),
    )
    sizes = ("folding", "compact", "standard", "longtail", "wide_cargo")
    rows = []
    for site_index, (site, width, demand) in enumerate(sites):
        for rack_index, (rack, rack_strength) in enumerate(base):
            for index, bike in enumerate(sizes):
                days = ("weekday", "weekend") if (rack_index + site_index) % 2 == 0 else ("weekday",)
                for survey in days:
                    visits = max(0, round(demand[index] * rack_strength[index] + rng.uniform(-1.4, 1.4)))
                    rows.append({"id": f"rack-count-{len(rows) + 1:03d}", "site": site, "rack_type": rack, "bike_size": bike,
                                 "survey": survey, "visits": visits, "available_width_cm": width})
    return rows
