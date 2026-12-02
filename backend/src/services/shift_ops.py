"""Shift planning, supplement intake, order issuance and rack pickup.

Concurrency model
-----------------
Every mutating shift transaction first takes the ``rack_shifts`` row lock
(``SELECT ... FOR UPDATE``) and only then touches orders/pickups. Supplement
recording (which replans and voids stale open orders) and pickup therefore
linearize on the shift row; the commit/lock order is the ledger order.

* A supplement committed first produces a new plan version and voids every
  still-``issued`` old order; a later pickup of such an order is rejected.
* A pickup committed first is recorded as a fixed placement: the following
  replan keeps the rack at its site, keeps counting it in inventory and in
  every fold total.
* Pickup is idempotent per order: the unique ``rack_pickups.order_id`` and
  the inventory ledger's unique order reference mean a retry never deducts
  stock twice and returns the plan snapshot/minimum score captured at pickup.
"""
import hashlib
import json
from uuid import uuid4

from psycopg.errors import UniqueViolation

from src.database import pool
from src.domain import shift as shift_domain
from src.domain.algorithm import RACK_WIDTH
from src.errors import Problem
from src.models import audit, datasets, shift as shift_model
from src.models import runs as runs_model
from src.services import exports


RACK_TYPES = tuple(RACK_WIDTH)
HALT_CODE = "holdout_score_unavailable"


def _plan(rows, dimensions, inventory, budget, fixed=()):
    """Run the planner, mapping bad combined observations to a 422 problem."""
    try:
        return shift_domain.schedule_shift(rows, dimensions, inventory, budget, fixed=fixed)
    except ValueError as error:
        raise Problem(422, "invalid_shift_observations", str(error)[:300]) from None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def clean_inventory(raw):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise Problem(422, "invalid_inventory", "Inventory must be a rack-type to stock mapping.")
    inventory = {}
    for rack in RACK_TYPES:
        value = raw.get(rack, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 500:
            raise Problem(422, "invalid_inventory",
                           f"Stock for {rack} must be an integer between 0 and 500.")
        inventory[rack] = value
    for rack in raw:
        if rack not in RACK_WIDTH:
            raise Problem(422, "invalid_inventory", f"Unknown rack type: {rack}.")
    return inventory


def checksum_rows(rows):
    return hashlib.sha256(
        json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def inventory_status(inventory, picked_counts):
    return {
        rack: {
            "stock": int(inventory.get(rack, 0)),
            "picked": int(picked_counts.get(rack, 0)),
            "remaining": int(inventory.get(rack, 0)) - int(picked_counts.get(rack, 0)),
        }
        for rack in RACK_TYPES
    }


def _order_dict(order):
    return dict(order) if order is not None else None


def shift_view(conn, shift):
    current_plan = None
    if shift["current_plan_id"] is not None:
        plan_row = shift_model.get_plan(conn, shift["current_plan_id"])
        if plan_row is not None:
            current_plan = plan_row["payload"]
    supplements = shift_model.list_supplements(conn, shift["id"])
    orders = shift_model.list_orders(conn, shift["id"])
    picked = shift_model.picked_counts(conn, shift["id"])
    return {
        "id": shift["id"],
        "name": shift["name"],
        "run_id": shift["run_id"],
        "dataset_id": shift["dataset_id"],
        "dimensions": shift["dimensions"],
        "budget": shift["budget"],
        "inventory": shift["inventory"],
        "inventory_status": inventory_status(shift["inventory"], picked),
        "status": shift["status"],
        "halt_code": shift["halt_code"],
        "halt_reason": shift["halt_reason"],
        "current_plan_id": shift["current_plan_id"],
        "current_plan": current_plan,
        "plan_versions": [dict(row) for row in shift_model.list_plan_versions(conn, shift["id"])],
        "supplements": [dict(row) for row in supplements],
        "orders": [dict(row) for row in orders],
        "created_by": shift["created_by"],
        "created_at": shift["created_at"],
        "updated_at": shift["updated_at"],
    }


def _pickup_readback(conn, order, pickup, shift, replayed):
    picked_counts = shift_model.picked_counts(conn, shift["id"])
    snapshot = pickup["plan_snapshot"] if pickup is not None else None
    return {
        "replayed": replayed,
        "order": _order_dict(order),
        "pickup": None if pickup is None else {
            "id": pickup["id"],
            "order_id": pickup["order_id"],
            "shift_id": pickup["shift_id"],
            "plan_id": pickup["plan_id"],
            "site": pickup["site"],
            "rack_type": pickup["rack_type"],
            "min_total_score": pickup["min_total_score"],
            "idempotency_key": pickup["idempotency_key"],
            "actor_id": pickup["actor_id"],
            "picked_at": pickup["picked_at"],
            "plan_version": snapshot.get("version") if isinstance(snapshot, dict) else None,
            "plan": snapshot,
        },
        "inventory_status": inventory_status(shift["inventory"], picked_counts),
    }


# ---------------------------------------------------------------------------
# Shift creation and reads
# ---------------------------------------------------------------------------

def create_shift(actor_id, data):
    # The shift may only inherit dimensions from an approved CA run.
    released = exports.publication(data.run_id)
    inventory = clean_inventory(data.inventory)
    with pool.connection() as conn:
        run = runs_model.retrieve(conn, data.run_id)
        dataset = datasets.retrieve(conn, run["dataset_id"])
        if dataset is None:
            raise Problem(404, "dataset_missing", "The approved run's observation batch is missing.")
        dimensions = int(run["parameters"]["dimensions"])
        plan = _plan(dataset["rows"], dimensions, inventory, data.budget, fixed=())
        plan["version"] = 1
        plan["run_id"] = str(data.run_id)
        shift = shift_model.insert_shift(
            conn, name=data.name, run_id=data.run_id, dataset_id=dataset["id"],
            dimensions=dimensions, budget=data.budget, inventory=inventory, actor_id=actor_id,
        )
        plan_row = shift_model.insert_plan(conn, shift_id=shift["id"], version=1, plan=plan)
        if plan["scorable"]:
            shift_model.activate_plan(conn, shift["id"], plan_row["id"])
        else:
            reason = plan["failures"][0]["reason"] if plan.get("failures") else "holdout score unavailable"
            shift_model.halt_shift(conn, shift["id"], HALT_CODE, reason)
        audit.record(conn, actor_id, "shift.created", shift["id"], {
            "run_id": str(data.run_id), "dimensions": dimensions, "budget": data.budget,
            "scorable": bool(plan["scorable"]), "min_total_score": plan.get("min_total_score"),
        })
        view = shift_view(conn, shift_model.get_shift(conn, shift["id"]))
    return view


def list_shifts(limit, offset):
    with pool.connection() as conn:
        return [dict(row) for row in shift_model.list_shifts(conn, limit, offset)]


def get_shift(shift_id):
    with pool.connection() as conn:
        shift = shift_model.get_shift(conn, shift_id)
        if shift is None:
            raise Problem(404, "shift_missing", "Shift was not found.")
        return shift_view(conn, shift)


def preview_plan(actor_id, data):
    """Stateless LOSO plan calculation for an approved run + supplements."""
    exports.publication(data.run_id)
    inventory = clean_inventory(data.inventory)
    with pool.connection() as conn:
        run = runs_model.retrieve(conn, data.run_id)
        base = datasets.retrieve(conn, run["dataset_id"])
        if base is None:
            raise Problem(404, "dataset_missing", "The run's observation batch is missing.")
        rows = list(base["rows"])
        for dataset_id in data.supplement_dataset_ids:
            supplement = datasets.retrieve(conn, dataset_id)
            if supplement is None:
                raise Problem(404, "supplement_dataset_missing", f"Batch {dataset_id} was not found.")
            rows.extend(supplement["rows"])
        plan = _plan(
            rows, int(run["parameters"]["dimensions"]), inventory, data.budget, fixed=()
        )
    return {"plan": plan, "run_id": data.run_id, "dimensions": plan["dimensions"]}


# ---------------------------------------------------------------------------
# Supplement intake -> atomic replan
# ---------------------------------------------------------------------------

def _combined_rows(conn, shift):
    base = datasets.retrieve(conn, shift["dataset_id"])
    if base is None:
        raise Problem(404, "dataset_missing", "The shift's base observation batch is missing.")
    rows = list(base["rows"])
    for supplement in shift_model.list_supplements(conn, shift["id"]):
        batch = datasets.retrieve(conn, supplement["dataset_id"])
        if batch is None:
            raise Problem(404, "supplement_dataset_missing",
                          f"Supplement batch {supplement['dataset_id']} was not found.")
        rows.extend(batch["rows"])
    return rows


def _fixed_picks(conn, shift_id):
    return [
        {
            "site": row["site"],
            "rack_type": row["rack_type"],
            "order_id": str(row["order_id"]),
            "picked_at": row["picked_at"].isoformat() if row["picked_at"] else None,
        }
        for row in shift_model.list_fixed_picks(conn, shift_id)
    ]


def _replan_locked(conn, shift, actor_id, *, trigger, supplement_seq=None):
    """Recompute the plan for the locked shift and advance the state machine."""
    rows = _combined_rows(conn, shift)
    fixed = _fixed_picks(conn, shift["id"])
    plan = _plan(
        rows, int(shift["dimensions"]), shift["inventory"], int(shift["budget"]), fixed=fixed
    )
    version = shift_model.next_plan_version(conn, shift["id"])
    plan["version"] = version
    plan["trigger"] = trigger
    plan["fixed_pick_count"] = len(fixed)
    plan_row = shift_model.insert_plan(conn, shift_id=shift["id"], version=version, plan=plan)

    if plan["scorable"]:
        voided = shift_model.void_open_orders(conn, shift["id"])
        shift_model.activate_plan(conn, shift["id"], plan_row["id"])
        audit.record(conn, actor_id, "shift.replanned", shift["id"], {
            "trigger": trigger, "plan_version": version, "supplement_seq": supplement_seq,
            "voided_orders": voided, "fixed_picks": len(fixed),
            "min_total_score": plan.get("min_total_score"),
        })
    else:
        reason = plan["failures"][0]["reason"] if plan.get("failures") else "holdout score unavailable"
        shift_model.halt_shift(conn, shift["id"], HALT_CODE, reason)
        audit.record(conn, actor_id, "shift.halted", shift["id"], {
            "trigger": trigger, "plan_version": version, "supplement_seq": supplement_seq,
            "failure": reason[:300],
        })
    return plan, version


def record_supplement(shift_id, actor_id, data):
    with pool.connection() as conn:
        shift = shift_model.get_shift(conn, shift_id, lock=True)
        if shift is None:
            raise Problem(404, "shift_missing", "Shift was not found.")

        if data.dataset_id is not None:
            batch = datasets.retrieve(conn, data.dataset_id)
            if batch is None:
                raise Problem(404, "dataset_missing", "Supplement observation batch was not found.")
            dataset_id = batch["id"]
            rows = batch["rows"]
            checksum = batch["checksum"]
            row_count = batch["row_count"]
        else:
            rows = [row.model_dump() for row in data.rows]
            checksum = checksum_rows(rows)
            item, created = datasets.insert(
                conn, data.name, checksum, rows, actor_id,
            )
            if item["checksum"] != checksum:
                raise Problem(409, "dataset_name_conflict",
                              "That name already identifies different observations.")
            dataset_id = item["id"]
            row_count = len(rows)

        try:
            supplement = shift_model.insert_supplement(
                conn, shift_id=shift["id"], dataset_id=dataset_id, row_count=row_count,
                checksum=checksum, note=data.note, actor_id=actor_id,
            )
        except UniqueViolation:
            raise Problem(409, "supplement_already_recorded",
                           "This observation batch is already recorded for the shift.") from None

        plan, version = _replan_locked(
            conn, shift, actor_id, trigger="supplement", supplement_seq=supplement["seq"]
        )
        view = shift_view(conn, shift_model.get_shift(conn, shift["id"]))
        return {"supplement": dict(supplement), "plan": plan, "plan_version": version, "shift": view}


def replan(shift_id, actor_id):
    with pool.connection() as conn:
        shift = shift_model.get_shift(conn, shift_id, lock=True)
        if shift is None:
            raise Problem(404, "shift_missing", "Shift was not found.")
        plan, version = _replan_locked(conn, shift, actor_id, trigger="manual")
        view = shift_view(conn, shift_model.get_shift(conn, shift["id"]))
        return {"plan": plan, "plan_version": version, "shift": view}


# ---------------------------------------------------------------------------
# Order issuance and pickup
# ---------------------------------------------------------------------------

def issue_orders(shift_id, actor_id, item_keys=None):
    with pool.connection() as conn:
        shift = shift_model.get_shift(conn, shift_id, lock=True)
        if shift is None:
            raise Problem(404, "shift_missing", "Shift was not found.")
        if shift["status"] != "active" or shift["current_plan_id"] is None:
            raise Problem(409, "new_orders_halted",
                          "A leave-one-site-out recomputation cannot score; issuing new orders is stopped.")
        plan_row = shift_model.get_plan(conn, shift["current_plan_id"])
        plan = plan_row["payload"]
        if not plan.get("scorable"):
            raise Problem(409, "new_orders_halted",
                          "The current plan has no valid leave-one-site-out scores; issuing new orders is stopped.")

        candidates = [item for item in plan["items"] if item.get("origin") == "planned"]
        if item_keys:
            wanted = set(item_keys)
            known = {item["item_key"] for item in candidates}
            unknown = wanted - known
            if unknown:
                raise Problem(422, "unknown_plan_item",
                              f"Plan has no issuable item: {sorted(unknown)[:5]}")
            candidates = [item for item in candidates if item["item_key"] in wanted]

        for item in candidates:
            shift_model.insert_order(
                conn, shift_id=shift["id"], plan_id=plan_row["id"],
                plan_version=int(plan.get("version", plan_row["version"])),
                item_key=item["item_key"], site=item["site"], rack_type=item["rack_type"],
                actor_id=actor_id,
            )
        orders = [dict(row) for row in shift_model.list_orders_for_plan(conn, plan_row["id"])]
        audit.record(conn, actor_id, "shift.orders_issued", shift["id"], {
            "plan_version": int(plan.get("version", plan_row["version"])),
            "requested_items": len(candidates), "orders_total_for_plan": len(orders),
        })
        return {
            "shift_id": shift["id"],
            "plan_id": plan_row["id"],
            "plan_version": int(plan.get("version", plan_row["version"])),
            "min_total_score": plan.get("min_total_score"),
            "orders": orders,
        }


def list_orders(shift_id):
    with pool.connection() as conn:
        shift = shift_model.get_shift(conn, shift_id)
        if shift is None:
            raise Problem(404, "shift_missing", "Shift was not found.")
        return [dict(row) for row in shift_model.list_orders(conn, shift_id)]


def get_order(order_id, expected_shift_id=None):
    with pool.connection() as conn:
        order = shift_model.get_order(conn, order_id)
        if order is None or (expected_shift_id is not None and order["shift_id"] != expected_shift_id):
            raise Problem(404, "order_missing", "Pickup order was not found.")
        pickup = shift_model.get_pickup_by_order(conn, order_id)
        shift = shift_model.get_shift(conn, order["shift_id"])
        return _pickup_readback(conn, order, pickup, shift, replayed=pickup is not None)


def pickup_order(order_id, actor_id, idempotency_key=None, expected_shift_id=None):
    with pool.connection() as conn:
        bare = shift_model.get_order(conn, order_id)
        if bare is None or (expected_shift_id is not None and bare["shift_id"] != expected_shift_id):
            raise Problem(404, "order_missing", "Pickup order was not found.")
        # Serialize per shift before touching the order row.
        shift = shift_model.get_shift(conn, bare["shift_id"], lock=True)
        order = shift_model.get_order(conn, order_id, lock=True)
        if shift is None or order is None:
            raise Problem(404, "order_missing", "Pickup order was not found.")

        existing = shift_model.get_pickup_by_order(conn, order_id)
        if existing is not None:
            # Retry: return the original pickup readback; never deduct again.
            return _pickup_readback(conn, order, existing, shift, replayed=True)

        if order["status"] == "voided":
            raise Problem(409, "order_superseded",
                          "This order was issued for a superseded plan and was not picked before "
                          "the supplement replan; old unpicked orders cannot be picked.")
        if order["status"] == "picked":
            raise Problem(409, "order_already_picked", "The order is already picked up.")
        if order["plan_id"] != shift["current_plan_id"]:
            raise Problem(409, "order_not_pickable",
                          "The order no longer matches the shift's current plan and cannot be picked.")

        plan_row = shift_model.get_plan(conn, order["plan_id"])
        snapshot = plan_row["payload"] if plan_row is not None else {}
        if not snapshot.get("scorable"):
            # A later recomputation may have halted new issuance while the last
            # good plan remains the operative arrangement for existing orders.
            raise Problem(409, "order_not_pickable",
                          "The order's plan has no valid leave-one-site-out scores.")
        picked_counts = shift_model.picked_counts(conn, shift["id"])
        stock = int(shift["inventory"].get(order["rack_type"], 0))
        if int(picked_counts.get(order["rack_type"], 0)) >= stock:
            raise Problem(409, "inventory_exhausted",
                          f"No remaining {order['rack_type']} racks in the shift inventory.")

        pickup_id = uuid4()
        pickup = shift_model.insert_pickup(
            conn, pickup_id=pickup_id, order_id=order["id"], shift_id=shift["id"],
            plan_id=order["plan_id"], site=order["site"], rack_type=order["rack_type"],
            min_total_score=snapshot.get("min_total_score"), snapshot=snapshot,
            idempotency_key=idempotency_key, actor_id=actor_id,
        )
        shift_model.insert_ledger(
            conn, shift_id=shift["id"], rack_type=order["rack_type"],
            order_id=order["id"], pickup_id=pickup_id,
        )
        shift_model.mark_order_picked(conn, order["id"])
        audit.record(conn, actor_id, "shift.rack_picked", order["id"], {
            "shift_id": str(shift["id"]), "plan_version": order["plan_version"],
            "site": order["site"], "rack_type": order["rack_type"],
            "idempotency_key": idempotency_key,
        })
        order = shift_model.get_order(conn, order_id, lock=True)
        return _pickup_readback(conn, order, pickup, shift, replayed=False)
