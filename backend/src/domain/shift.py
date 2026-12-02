"""Leave-one-site-out robust scheduling for the bike-rack shift pilot.

The shift reuses the CA dimensions that were approved for the upstream run.
For every site ("场") the correspondence analysis is refit after holding that
site's observations out, and the site/rack match scores are recomputed from
the refit over the same canonical rack/size catalog.

A shift plan assigns at most one width-qualified rack type to each site.
Per-type stock (``inventory``) and the shift budget cap the number of trial
racks. The selection is lexicographic:

1. maximize the number of arranged points (placements);
2. among maximum-cardinality plans, maximize the minimum whole-shift total
   score observed across all leave-one-site-out recomputations.

Racks already picked up on earlier plan versions are fixed at their original
sites: they keep consuming per-type stock and remain part of every fold
total.
"""
from __future__ import annotations

import math
import time
from collections import Counter, defaultdict

import numpy as np

from src.domain.algorithm import BIKE_SIZES, RACK_WIDTH, _decompose

RACK_ORDER = tuple(RACK_WIDTH)

SCHEMA = "loso-robust-shift-plan/v1"
SCORE_EPS = 1e-9
NODE_LIMIT = 1_000_000
SEARCH_TIME_LIMIT_SECONDS = 2.0


class HoldoutScoreError(ValueError):
    """A leave-one-site-out fold cannot be refit/scored."""

    def __init__(self, held_site: str, reason: str):
        super().__init__(f"Leave-one-site-out fold for {held_site!r} cannot score: {reason}")
        self.held_site = held_site
        self.reason = reason


class PlanConstraintError(ValueError):
    """The fixed picks or inventory/budget configuration is infeasible."""


def aggregate_observations(rows):
    """Sum survey counts across batches while checking site width consistency."""
    counts: Counter = Counter()
    site_sizes: dict[str, Counter] = defaultdict(Counter)
    clearance: dict[str, int] = {}
    for row in rows:
        site, rack, size = row["site"], row["rack_type"], row["bike_size"]
        if rack not in RACK_WIDTH:
            raise ValueError(f"Rack type {rack!r} is outside the survey catalog.")
        if size not in BIKE_SIZES:
            raise ValueError(f"Bicycle size {size!r} is outside the survey catalog.")
        width = int(row["available_width_cm"])
        previous = clearance.setdefault(site, width)
        if previous != width:
            raise ValueError(f"Site {site} has contradictory clearance readings.")
        counts[rack, size] += int(row["visits"])
        site_sizes[site][size] += int(row["visits"])
    return counts, dict(site_sizes), clearance


def _distribution(sizes: Counter) -> np.ndarray:
    total = sizes.total()
    return np.array([sizes[size] for size in BIKE_SIZES], dtype=float) / max(total, 1)


def leave_one_site_out(rows, dimensions: int):
    """Refit CA once per held-out site and score every site/rack option.

    Returns a dict with ``scorable`` flag. When any fold fails, ``failures``
    lists the held site and reason and no score matrix is guaranteed.
    """
    _counts, site_sizes, clearance = aggregate_observations(rows)
    sites = sorted(site_sizes)
    distributions = {site: _distribution(site_sizes[site]) for site in sites}

    score_matrix: dict[str, dict[str, dict[str, float]]] = {}
    fold_summaries = []
    failures = []
    for held in sites:
        fold_rows = [row for row in rows if row["site"] != held]
        try:
            fold_counts, _fold_sizes, _ = aggregate_observations(fold_rows)
            lift, _rack_coords, _size_coords, inertia = _decompose(fold_counts, dimensions)
        except ValueError as error:
            failures.append({"held_site": held, "reason": str(error)[:300]})
            continue
        matches = {}
        for site in sites:
            dist = distributions[site]
            matches[site] = {
                rack: round(float(lift[index] @ dist), 8)
                for index, rack in enumerate(RACK_WIDTH)
            }
        score_matrix[held] = matches
        inertia_share = round(float(inertia[:dimensions].sum() / inertia.sum()), 8)
        fold_summaries.append({
            "held_site": held,
            "dimensions": dimensions,
            "retained_inertia_share": inertia_share,
            "matches": matches,
        })

    return {
        "scorable": not failures,
        "sites": sites,
        "clearance_cm": {site: clearance[site] for site in sites},
        "fold_count": len(fold_summaries),
        "folds": fold_summaries,
        "score_matrix": score_matrix,
        "failures": failures,
    }


# ---------------------------------------------------------------------------
# Max-flow for the primary (cardinality) objective
# ---------------------------------------------------------------------------

class _Dinic:
    def __init__(self, n):
        self.n = n
        self.graph = [[] for _ in range(n)]

    def add_edge(self, source, target, capacity):
        forward = [target, capacity, len(self.graph[target])]
        backward = [source, 0, len(self.graph[source])]
        self.graph[source].append(forward)
        self.graph[target].append(backward)

    def max_flow(self, source, sink):
        total = 0
        while True:
            level = [-1] * self.n
            level[source] = 0
            queue = [source]
            for node in queue:
                for target, capacity, _rev in self.graph[node]:
                    if capacity > 0 and level[target] < 0:
                        level[target] = level[node] + 1
                        queue.append(target)
            if level[sink] < 0:
                return total
            pointer = [0] * self.n

            def augment(node, pushed):
                if node == sink:
                    return pushed
                while pointer[node] < len(self.graph[node]):
                    edge = self.graph[node][pointer[node]]
                    target, capacity, rev = edge
                    if capacity > 0 and level[target] == level[node] + 1:
                        sent = augment(target, min(pushed, capacity))
                        if sent:
                            edge[1] -= sent
                            self.graph[target][rev][1] += sent
                            return sent
                    pointer[node] += 1
                return 0

            while True:
                sent = augment(source, 10**9)
                if not sent:
                    break
                total += sent


def max_new_placements(free_sites, feasible, capacities):
    """Maximum number of new site/rack assignments under per-type stock."""
    rack_index = {rack: i for i, rack in enumerate(RACK_WIDTH)}
    source = 0
    site_base = 1
    rack_base = site_base + len(free_sites)
    sink = rack_base + len(RACK_WIDTH)
    dinic = _Dinic(sink + 1)
    for i, site in enumerate(free_sites):
        dinic.add_edge(source, site_base + i, 1)
    for i, site in enumerate(free_sites):
        for rack in feasible[site]:
            dinic.add_edge(site_base + i, rack_base + rack_index[rack], 1)
    for rack, index in rack_index.items():
        dinic.add_edge(rack_base + index, sink, max(0, int(capacities[rack])))
    return dinic.max_flow(source, sink)


# ---------------------------------------------------------------------------
# Secondary objective: exact max-min over fold totals (small catalog, sites)
# ---------------------------------------------------------------------------

class _Search:
    """Branch-and-bound over site assignments.

    The search is exact whenever it finishes within the node/time budget; the
    greedy seed always provides a feasible incumbent so a budgeted stop still
    returns a strong plan. The community pilot has a handful of sites, so the
    exhaustive path is the common one.
    """

    def __init__(self, sites, order, feasible, score, fold_sites,
                 fixed_constant, capacities, need):
        self.sites = list(sites)                     # canonical (name-sorted)
        self.order = list(order)                    # DFS visit order
        self.feasible = feasible
        self.score = score                          # score[fold][site][rack]
        self.fold_sites = list(fold_sites)
        self.fixed_constant = dict(fixed_constant)
        self.capacities = dict(capacities)
        self.need = need
        self.site_rank = {site: i for i, site in enumerate(self.sites)}
        self.rack_rank = {rack: i for i, rack in enumerate(RACK_ORDER)}
        self.best_w = float("-inf")
        self.best_tuple = None
        self.nodes = 0
        self.truncated = False
        self.started = time.monotonic()
        self._suffix_prefix = self._build_suffix_bounds()

    def _build_suffix_bounds(self):
        """Per DFS position/fold, descending option scores with prefix sums."""
        prefixes = []
        for pos in range(len(self.order) + 1):
            table = {}
            for held in self.fold_sites:
                values = []
                for site in self.order[pos:]:
                    for rack in self.feasible[site]:
                        values.append(self.score[held][site][rack])
                values.sort(reverse=True)
                pref = [0.0]
                for value in values:
                    pref.append(pref[-1] + value)
                table[held] = pref
            prefixes.append(table)
        return prefixes

    def upper_bound(self, pos, placed, current):
        """Relaxed upper bound on the final bottleneck at DFS position."""
        need_more = self.need - placed
        if need_more <= 0:
            return min(self.fixed_constant[h] + current[h] for h in self.fold_sites)
        bound = math.inf
        table = self._suffix_prefix[pos]
        for held in self.fold_sites:
            pref = table[held]
            k = min(need_more, len(pref) - 1)
            addition = pref[k]
            bound = min(bound, self.fixed_constant[held] + current[held] + addition)
        return bound

    def greedy_seed(self):
        """A feasible maximin greedy solution used to seed branch-and-bound."""
        assigned = {}
        used = Counter()
        current = {held: 0.0 for held in self.fold_sites}
        free = set(self.sites)
        for _ in range(self.need):
            best_choice = None
            best_value = float("-inf")
            best_tie = None
            for site in sorted(free):
                for rack in self.feasible[site]:
                    if used[rack] >= self.capacities[rack]:
                        continue
                    value = min(
                        self.fixed_constant[held] + current[held]
                        + self.score[held][site][rack]
                        for held in self.fold_sites
                    )
                    tie = (self.site_rank[site], self.rack_rank[rack])
                    if best_choice is None or value > best_value + SCORE_EPS or (
                        abs(value - best_value) <= SCORE_EPS and tie < best_tie
                    ):
                        best_value = value
                        best_choice = (site, rack)
                        best_tie = tie
            if best_choice is None:
                break
            site, rack = best_choice
            assigned[site] = rack
            used[rack] += 1
            for held in self.fold_sites:
                current[held] += self.score[held][site][rack]
            free.remove(site)
        if len(assigned) != self.need:
            return None, float("-inf")
        total_w = min(self.fixed_constant[h] + current[h] for h in self.fold_sites)
        canonical = tuple(assigned.get(s) for s in self.sites)
        return canonical, total_w

    def _record_leaf(self, decisions, current):
        totals = {h: self.fixed_constant[h] + current[h] for h in self.fold_sites}
        width = min(totals.values())
        canonical = tuple(decisions.get(s) for s in self.sites)
        if width > self.best_w + SCORE_EPS:
            self.best_w = width
            self.best_tuple = canonical
        elif abs(width - self.best_w) <= SCORE_EPS and (
            self.best_tuple is None or canonical < self.best_tuple
        ):
            self.best_w = width
            self.best_tuple = canonical

    def run(self):
        seed_tuple, seed_w = self.greedy_seed()
        if seed_tuple is not None:
            self.best_w = seed_w
            self.best_tuple = seed_tuple

        decisions: dict[str, str | None] = {}
        used = Counter()
        current = {held: 0.0 for held in self.fold_sites}
        order_len = len(self.order)

        def dfs(pos, placed):
            self.nodes += 1
            if self.nodes > NODE_LIMIT or (
                self.nodes % 2048 == 0 and time.monotonic() - self.started > SEARCH_TIME_LIMIT_SECONDS
            ):
                self.truncated = True
                return
            if placed + (order_len - pos) < self.need:
                return
            if pos == order_len:
                if placed == self.need:
                    self._record_leaf(decisions, current)
                return
            if self.upper_bound(pos, placed, current) < self.best_w - 1e-7:
                return
            site = self.order[pos]
            # Branch: leave this site unassigned.
            decisions[site] = None
            dfs(pos + 1, placed)
            del decisions[site]
            if self.truncated:
                return
            # Branch: assign each width-qualified, stock-available rack.
            for rack in self.feasible[site]:
                if used[rack] >= self.capacities[rack]:
                    continue
                used[rack] += 1
                for held in self.fold_sites:
                    current[held] += self.score[held][site][rack]
                decisions[site] = rack
                dfs(pos + 1, placed + 1)
                decisions[site] = None
                for held in self.fold_sites:
                    current[held] -= self.score[held][site][rack]
                used[rack] -= 1
                if self.truncated:
                    return

        dfs(0, 0)
        return self.best_tuple, self.best_w, self.nodes, self.truncated


def optimize_assignment(free_sites, feasible, score, fold_sites, fixed_items, capacities, need):
    """Lexicographic stage-2 optimization.

    Returns ``(canonical_tuple, min_total, nodes, truncated)`` where the
    canonical tuple follows the sorted ``free_sites`` order and each entry is
    a rack type or ``None``.
    """
    fixed_constant = {held: 0.0 for held in fold_sites}
    for item in fixed_items:
        for held in fold_sites:
            fixed_constant[held] += score[held][item["site"]][item["rack_type"]]

    order = sorted(free_sites, key=lambda site: (len(feasible[site]), site))
    search = _Search(
        sites=sorted(free_sites),
        order=order,
        feasible=feasible,
        score=score,
        fold_sites=list(fold_sites),
        fixed_constant=fixed_constant,
        capacities=dict(capacities),
        need=need,
    )
    return search.run()


# ---------------------------------------------------------------------------
# Public scheduling entry point
# ---------------------------------------------------------------------------

def schedule_shift(rows, dimensions, inventory, budget, fixed=()):
    """Build the robust shift plan for combined observation rows.

    ``inventory`` maps every catalog rack type to total stock (missing types
    mean zero stock). ``budget`` is the total placement cap including fixed
    picks. ``fixed`` is a sequence of ``{"site", "rack_type", ...}`` picks
    already physically placed.
    """
    dimensions = int(dimensions)
    if dimensions not in (1, 2):
        raise PlanConstraintError("The approved CA dimensions must be 1 or 2.")
    budget = int(budget)
    if budget < 0 or budget > 500:
        raise PlanConstraintError("Shift budget must be between 0 and 500.")

    stock = {}
    for rack in RACK_WIDTH:
        value = int(inventory.get(rack, 0) or 0)
        if value < 0 or value > 500:
            raise PlanConstraintError(f"Inventory for {rack} must be between 0 and 500.")
        stock[rack] = value
    for rack in inventory:
        if rack not in RACK_WIDTH:
            raise PlanConstraintError(f"Unknown rack type in inventory: {rack}")

    loso = leave_one_site_out(rows, dimensions)
    base = {
        "schema": SCHEMA,
        "dimensions": dimensions,
        "objective": {
            "primary": "maximize_placed_points",
            "secondary": "maximize_min_leave_one_site_out_shift_total",
            "folds": "leave_one_site_out",
        },
        "sites": loso["sites"],
        "clearance_cm": loso["clearance_cm"],
        "inventory": {rack: {"stock": stock[rack]} for rack in RACK_WIDTH},
        "budget": budget,
        "fold_count": loso["fold_count"],
        "fold_scores": loso["folds"],
        "score_matrix": loso["score_matrix"],
    }
    if not loso["scorable"]:
        base.update({
            "scorable": False,
            "failures": loso["failures"],
            "items": [],
            "fold_totals": {},
            "min_total_score": None,
            "maximin_fold": None,
            "placed_count": 0,
            "new_count": 0,
            "fixed_count": 0,
            "deferred_sites": list(loso["sites"]),
            "inventory_usage": {rack: {"stock": stock[rack], "fixed": 0, "new": 0, "placed": 0}
                                for rack in RACK_WIDTH},
            "solver": {"method": "none", "reason": "holdout_score_unavailable"},
        })
        return base

    sites = loso["sites"]
    clearance = loso["clearance_cm"]
    score = loso["score_matrix"]
    fold_sites = [fold["held_site"] for fold in loso["folds"]]

    # Validate and normalize fixed (already picked) placements.
    fixed_items = []
    fixed_counts = Counter()
    fixed_sites = set()
    for raw in fixed:
        site = raw["site"]
        rack = raw["rack_type"]
        if site not in clearance:
            raise PlanConstraintError(f"Picked rack references unknown site {site!r}.")
        if rack not in RACK_WIDTH:
            raise PlanConstraintError(f"Picked rack has unknown type {rack!r}.")
        if RACK_WIDTH[rack] > clearance[site]:
            raise PlanConstraintError(
                f"Picked {rack} at {site} no longer satisfies net-width clearance."
            )
        if site in fixed_sites:
            raise PlanConstraintError(f"Site {site} already has a picked rack at its origin.")
        fixed_sites.add(site)
        fixed_counts[rack] += 1
        fixed_items.append({
            "item_key": f"{site}:{rack}",
            "site": site,
            "rack_type": rack,
            "required_width_cm": RACK_WIDTH[rack],
            "available_width_cm": clearance[site],
            "clearance_margin_cm": clearance[site] - RACK_WIDTH[rack],
            "origin": "fixed",
            "picked_order_id": raw.get("order_id"),
            "picked_at": raw.get("picked_at"),
            "fold_scores": {held: score[held][site][rack] for held in fold_sites},
        })

    for rack in RACK_WIDTH:
        if fixed_counts[rack] > stock[rack]:
            raise PlanConstraintError(
                f"Already picked {fixed_counts[rack]} {rack} racks exceed inventory {stock[rack]}."
            )
    if len(fixed_items) > budget:
        raise PlanConstraintError("Already picked racks exceed the shift budget.")

    capacities = {rack: stock[rack] - fixed_counts[rack] for rack in RACK_WIDTH}
    remaining_budget = budget - len(fixed_items)
    free_sites = [site for site in sites if site not in fixed_sites]
    feasible = {
        site: [rack for rack in RACK_WIDTH if RACK_WIDTH[rack] <= clearance[site]]
        for site in free_sites
    }

    flow_count = max_new_placements(free_sites, feasible, capacities) if free_sites else 0
    need = max(0, min(flow_count, remaining_budget, len(free_sites)))

    canonical_tuple, min_total, nodes, truncated = optimize_assignment(
        free_sites, feasible, score, fold_sites, fixed_items, capacities, need
    )
    if canonical_tuple is None:
        canonical_tuple = tuple(None for _ in free_sites)
        min_total = min(
            sum(score[held][item["site"]][item["rack_type"]] for item in fixed_items)
            for held in fold_sites
        )

    new_items = []
    new_counts = Counter()
    for site, rack in zip(sorted(free_sites), canonical_tuple):
        if rack is None:
            continue
        new_counts[rack] += 1
        new_items.append({
            "item_key": f"{site}:{rack}",
            "site": site,
            "rack_type": rack,
            "required_width_cm": RACK_WIDTH[rack],
            "available_width_cm": clearance[site],
            "clearance_margin_cm": clearance[site] - RACK_WIDTH[rack],
            "origin": "planned",
            "fold_scores": {held: score[held][site][rack] for held in fold_sites},
        })

    items = fixed_items + new_items
    # Stable item ordering: canonical site order, then catalog rack order.
    items.sort(key=lambda item: (sites.index(item["site"]), RACK_ORDER.index(item["rack_type"])))

    fold_totals = {}
    for held in fold_sites:
        total = sum(item["fold_scores"][held] for item in items)
        fold_totals[held] = round(float(total), 8)
    min_total_score = round(min(fold_totals.values()), 8) if fold_totals else 0.0
    maximin_fold = min(fold_totals, key=lambda held: (fold_totals[held], held)) if fold_totals else None

    usage = {}
    for rack in RACK_WIDTH:
        fixed_n = fixed_counts[rack]
        new_n = new_counts[rack]
        usage[rack] = {
            "stock": stock[rack],
            "fixed": fixed_n,
            "new": new_n,
            "placed": fixed_n + new_n,
            "remaining": stock[rack] - fixed_n - new_n,
        }

    assigned_sites = {item["site"] for item in items}
    deferred = [site for site in sites if site not in assigned_sites]

    base.update({
        "scorable": True,
        "failures": [],
        "items": items,
        "fold_totals": fold_totals,
        "min_total_score": min_total_score,
        "maximin_fold": maximin_fold,
        "placed_count": len(items),
        "new_count": len(new_items),
        "fixed_count": len(fixed_items),
        "deferred_sites": deferred,
        "inventory_usage": usage,
        "solver": {
            "method": "lexicographic_maxflow_then_exact_maximin_dfs",
            "max_flow_count": flow_count,
            "requested_new_count": need,
            "search_nodes": nodes,
            "search_truncated": truncated,
            "optimal": not truncated,
        },
    })
    return base
