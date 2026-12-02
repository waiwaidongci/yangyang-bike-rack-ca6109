"""Handoff criterion for 社区自行车停放架改造布点."""


RULE = {"metric": 'retained_inertia_share', "operator": '>=', "threshold": 0.82,
        "success_action": 'release_bike_rack_pilot_cards', "fallback_action": 'collect_rack_dimension_counts'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
