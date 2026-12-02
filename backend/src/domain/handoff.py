"""Give each site one width-compatible pilot rack and diversify the first allocation."""
from collections import Counter


def _option_priority(row):
    return (-row["association_lift"], -row["site_visits"], row["site"], row["rack_type"])


def plan(records, capacity):
    eligible = sorted((row for row in records if not row["review"]), key=_option_priority)
    by_site = {}
    for row in eligible:
        by_site.setdefault(row["site"], row)
    options = list(by_site.values())
    items = []
    rack_counts = Counter()
    while options and len(items) < capacity:
        chosen = min(options, key=lambda row: (rack_counts[row["rack_type"]], _option_priority(row)))
        options.remove(chosen)
        rack_counts[chosen["rack_type"]] += 1
        items.append({"id": chosen["id"], "site": chosen["site"], "rack_type": chosen["rack_type"],
                      "target_size": chosen["target_size"], "association_lift": chosen["association_lift"],
                      "side_clearance_margin_cm": chosen["available_width_cm"] - chosen["required_width_cm"]})
    candidates = {row["site"] for row in eligible}
    return {"items": items, "capacity_unit": "one_rack_trial_at_one_site",
            "rack_type_slots": dict(rack_counts), "unused_slots": capacity - len(items),
            "deferred_sites": [row["site"] for row in sorted(options, key=_option_priority)],
            "no_supported_rack_sites": sorted({row["site"] for row in records} - candidates)}
