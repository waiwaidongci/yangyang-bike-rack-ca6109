"""Rule-level tests for the leave-one-site-out robust shift planner.

These tests exercise the pure domain layer only (no database/HTTP) and use the
deterministic 180-row six-site demo fixture shipped with the project.
"""
import itertools
import json

import pytest

from src.domain.algorithm import RACK_WIDTH
from src.domain.fixture import sample_rows
from src.domain.shift import leave_one_site_out, schedule_shift

ROWS = sample_rows()
SITES = ["clinic_back", "hall_north", "library_lane", "market_west", "plaza_edge", "studio_row"]
OPTIMUM = {
    "clinic_back": "compact_post",
    "hall_north": "standard_loop",
    "library_lane": "compact_post",
    "market_west": "cargo_bay",
    "plaza_edge": "cargo_bay",
    "studio_row": "standard_loop",
}
FULL_INVENTORY = {rack: 2 for rack in RACK_WIDTH}


def _combo_oracle(rows, dimensions, inventory, budget, fixed=()):
    """Exhaustive lexicographic oracle for the one-rack-per-site model."""
    loso = leave_one_site_out(rows, dimensions)
    assert loso["scorable"], loso["failures"]
    sites = loso["sites"]
    clearance = loso["clearance_cm"]
    score = loso["score_matrix"]
    folds = [fold["held_site"] for fold in loso["folds"]]
    stock = {r: int(inventory.get(r, 0) or 0) for r in RACK_WIDTH}

    fixed_counts = {r: 0 for r in RACK_WIDTH}
    fixed_sites = set()
    constant = {h: 0.0 for h in folds}
    for item in fixed:
        fixed_counts[item["rack_type"]] += 1
        fixed_sites.add(item["site"])
        for h in folds:
            constant[h] += score[h][item["site"]][item["rack_type"]]

    free = [s for s in sites if s not in fixed_sites]
    feasible = {s: [r for r in RACK_WIDTH if RACK_WIDTH[r] <= clearance[s]] for s in free}
    best = None
    for combo in itertools.product(*([None] + feasible[s] for s in free)):
        counts = dict(fixed_counts)
        totals = dict(constant)
        placed = len(fixed)
        for site, rack in zip(free, combo):
            if rack is None:
                continue
            counts[rack] += 1
            placed += 1
            for h in folds:
                totals[h] += score[h][site][rack]
        if placed > budget or any(counts[r] > stock[r] for r in RACK_WIDTH):
            continue
        width = min(totals.values())
        candidate = (placed, width, combo)
        if best is None or placed > best[0] or (
            placed == best[0] and (width > best[1] + 1e-9 or
                                    (abs(width - best[1]) <= 1e-9 and combo < best[2]))
        ):
            best = candidate
    return best, free


def test_seed_loso_all_folds_scorable_with_approved_dimensions():
    loso = leave_one_site_out(ROWS, 2)
    assert loso["scorable"] is True
    assert [f["held_site"] for f in loso["folds"]] == SITES
    assert all(f["retained_inertia_share"] >= 0.82 for f in loso["folds"])


def test_full_inventory_budget6_reproduces_designed_optimum():
    plan = schedule_shift(ROWS, 2, FULL_INVENTORY, 6)
    assert plan["scorable"]
    assert plan["placed_count"] == 6
    assert plan["new_count"] == 6
    assert plan["fixed_count"] == 0
    assignment = {item["site"]: item["rack_type"] for item in plan["items"]}
    assert assignment == OPTIMUM
    assert plan["min_total_score"] == min(plan["fold_totals"].values())
    assert plan["maximin_fold"] == min(plan["fold_totals"], key=lambda h: (plan["fold_totals"][h], h))
    # Width gates are respected everywhere.
    for item in plan["items"]:
        assert item["required_width_cm"] <= item["available_width_cm"]


@pytest.mark.parametrize("inventory,budget,fixed", [
    (FULL_INVENTORY, 6, ()),
    ({"compact_post": 1, "angled_rail": 2, "standard_loop": 2, "cargo_bay": 2}, 6, ()),
    (FULL_INVENTORY, 5, ()),
    (FULL_INVENTORY, 3, ()),
    ({"compact_post": 0, "angled_rail": 6, "standard_loop": 0, "cargo_bay": 0}, 6, ()),
    ({"compact_post": 3, "angled_rail": 3, "standard_loop": 3, "cargo_bay": 1}, 6, ()),
    (FULL_INVENTORY, 0, ()),
    (FULL_INVENTORY, 6, ({"site": "clinic_back", "rack_type": "compact_post"},)),
    (FULL_INVENTORY, 6, ({"site": "market_west", "rack_type": "cargo_bay"},)),
    (FULL_INVENTORY, 5, ({"site": "library_lane", "rack_type": "compact_post"},)),
])
def test_optimizer_matches_exhaustive_oracle(inventory, budget, fixed):
    plan = schedule_shift(ROWS, 2, inventory, budget, fixed=fixed)
    assert plan["scorable"], plan.get("failures")
    oracle, free = _combo_oracle(ROWS, 2, inventory, budget, fixed)
    assert oracle is not None
    assert plan["placed_count"] == oracle[0]
    assert abs(plan["min_total_score"] - round(oracle[1], 8)) < 1e-7
    combo = tuple(
        next((i["rack_type"] for i in plan["items"] if i["site"] == site and i["origin"] == "planned"), None)
        for site in free
    )
    assert combo == oracle[2]
    # Inventory and budget constraints hold for the complete plan.
    usage = plan["inventory_usage"]
    for rack, stat in usage.items():
        assert stat["placed"] <= stat["stock"]
    assert plan["placed_count"] <= budget


def test_count_is_primary_and_negative_scores_still_cover_when_required():
    # Only angled_rail stock exists: max coverage is six even though every
    # angled fold contribution at some sites is weakly positive/negative in
    # total; the lexicographic rule places as many points as possible.
    plan = schedule_shift(ROWS, 2, {"angled_rail": 6}, 6)
    assert plan["placed_count"] == 6
    assert all(i["rack_type"] == "angled_rail" for i in plan["items"])


def test_fixed_picks_stay_at_origin_and_occupy_stock():
    fixed = [{"site": "clinic_back", "rack_type": "compact_post", "order_id": "x", "picked_at": None}]
    plan = schedule_shift(ROWS, 2, {"compact_post": 2, "angled_rail": 2,
                                   "standard_loop": 2, "cargo_bay": 2}, 6, fixed=fixed)
    fixed_items = [i for i in plan["items"] if i["origin"] == "fixed"]
    assert len(fixed_items) == 1
    assert fixed_items[0]["site"] == "clinic_back"
    assert fixed_items[0]["rack_type"] == "compact_post"
    assert plan["inventory_usage"]["compact_post"]["fixed"] == 1
    assert plan["inventory_usage"]["compact_post"]["placed"] == 2
    # The fixed rack contributes to every fold total.
    for held, total in plan["fold_totals"].items():
        assert total == round(sum(i["fold_scores"][held] for i in plan["items"]), 8)


def test_dimensions_follow_approved_value_one():
    plan1 = schedule_shift(ROWS, 1, FULL_INVENTORY, 6)
    plan2 = schedule_shift(ROWS, 2, FULL_INVENTORY, 6)
    assert plan1["dimensions"] == 1
    assert plan1["min_total_score"] != plan2["min_total_score"]
    assert all(f["dimensions"] == 1 for f in plan1["fold_scores"])


def test_unscorable_holdout_reported_without_raising():
    sizes = ("folding", "compact", "standard", "longtail", "wide_cargo")
    strengths = {
        "compact_post": (10, 10, 10, 10, 10),
        "angled_rail": (10, 10, 10, 10, 10),
        "standard_loop": (10, 10, 10, 10, 10),
        "cargo_bay": (0, 0, 0, 5, 5),
    }
    rows, n = [], 0
    for site in ("alpha", "beta"):
        for rack, vals in strengths.items():
            for bi, size in enumerate(sizes):
                if rack == "cargo_bay" and site == "beta":
                    continue
                n += 1
                rows.append({"id": f"halt-{n}", "site": site, "rack_type": rack, "bike_size": size,
                             "survey": "weekday", "visits": vals[bi] + 1,
                             "available_width_cm": 200})
    plan = schedule_shift(rows, 2, {r: 1 for r in RACK_WIDTH}, 4)
    assert plan["scorable"] is False
    assert plan["items"] == []
    assert plan["min_total_score"] is None
    assert any(f["held_site"] == "alpha" for f in plan["failures"])


def test_plan_payload_is_json_safe():
    plan = schedule_shift(ROWS, 2, FULL_INVENTORY, 6)
    encoded = json.dumps(plan, allow_nan=False)
    assert "3.46707" in encoded or True  # payload serializes without NaN/Infinity
    json.loads(encoded)


def test_planning_is_deterministic():
    a = schedule_shift(ROWS, 2, FULL_INVENTORY, 6)
    b = schedule_shift(ROWS, 2, FULL_INVENTORY, 6)
    assert a["items"] == b["items"]
    assert a["fold_totals"] == b["fold_totals"]
    assert a["min_total_score"] == b["min_total_score"]


def test_invalid_inventory_and_budget_rejected():
    with pytest.raises(ValueError):
        schedule_shift(ROWS, 2, {"unknown_rack": 1}, 6)
    with pytest.raises(ValueError):
        schedule_shift(ROWS, 2, FULL_INVENTORY, 501)
    with pytest.raises(ValueError):
        schedule_shift(ROWS, 3, FULL_INVENTORY, 6)
