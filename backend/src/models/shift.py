"""Data access for shift planning, supplements, orders and pickups."""
from uuid import uuid4

from psycopg.types.json import Jsonb


SHIFT_SUMMARY = (
    "id, name, run_id, dataset_id, dimensions, budget, inventory, status, "
    "halt_code, halt_reason, current_plan_id, created_by, created_at, updated_at"
)

PLAN_COLUMNS = "id, shift_id, version, scorable, dimensions, fold_count, placed_count, min_total_score, payload, created_at"

ORDER_COLUMNS = (
    "id, shift_id, plan_id, plan_version, item_key, site, rack_type, status, "
    "issued_by, created_at, picked_at, voided_at"
)


def insert_shift(conn, *, name, run_id, dataset_id, dimensions, budget, inventory, actor_id):
    row = conn.execute(
        f"""INSERT INTO rack_shifts
            (id, name, run_id, dataset_id, dimensions, budget, inventory, created_by)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING {SHIFT_SUMMARY}""",
        (uuid4(), name, run_id, dataset_id, dimensions, budget, Jsonb(inventory), actor_id),
    ).fetchone()
    return row


def get_shift(conn, shift_id, lock=False):
    statement = f"SELECT {SHIFT_SUMMARY} FROM rack_shifts WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (shift_id,)).fetchone()


def list_shifts(conn, limit, offset):
    return conn.execute(
        f"SELECT {SHIFT_SUMMARY} FROM rack_shifts ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def touch_shift(conn, shift_id):
    conn.execute("UPDATE rack_shifts SET updated_at=now() WHERE id=%s", (shift_id,))


def insert_supplement(conn, *, shift_id, dataset_id, row_count, checksum, note, actor_id):
    return conn.execute(
        """INSERT INTO rack_shift_supplements
           (id, shift_id, dataset_id, row_count, checksum, note, created_by)
           VALUES (%s,%s,%s,%s,%s,%s,%s)
           RETURNING id, shift_id, dataset_id, seq, row_count, checksum, note,
                     created_by, recorded_at""",
        (uuid4(), shift_id, dataset_id, row_count, checksum, note, actor_id),
    ).fetchone()


def list_supplements(conn, shift_id):
    return conn.execute(
        """SELECT id, shift_id, dataset_id, seq, row_count, checksum, note,
                  created_by, recorded_at
           FROM rack_shift_supplements WHERE shift_id=%s ORDER BY seq, id""",
        (shift_id,),
    ).fetchall()


def next_plan_version(conn, shift_id):
    return conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS version FROM rack_shift_plans WHERE shift_id=%s",
        (shift_id,),
    ).fetchone()["version"]


def insert_plan(conn, *, shift_id, version, plan):
    return conn.execute(
        f"""INSERT INTO rack_shift_plans
            (id, shift_id, version, scorable, dimensions, fold_count, placed_count,
             min_total_score, payload)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING {PLAN_COLUMNS}""",
        (
            uuid4(), shift_id, version, bool(plan["scorable"]), int(plan["dimensions"]),
            int(plan.get("fold_count", 0)), int(plan.get("placed_count", 0)),
            plan.get("min_total_score"), Jsonb(plan),
        ),
    ).fetchone()


def get_plan(conn, plan_id):
    return conn.execute(f"SELECT {PLAN_COLUMNS} FROM rack_shift_plans WHERE id=%s", (plan_id,)).fetchone()


def list_plan_versions(conn, shift_id):
    return conn.execute(
        """SELECT id, version, scorable, fold_count, placed_count, min_total_score, created_at
           FROM rack_shift_plans WHERE shift_id=%s ORDER BY version DESC""",
        (shift_id,),
    ).fetchall()


def activate_plan(conn, shift_id, plan_id):
    conn.execute(
        """UPDATE rack_shifts
           SET current_plan_id=%s, status='active', halt_code=NULL, halt_reason=NULL,
               updated_at=now()
           WHERE id=%s""",
        (plan_id, shift_id),
    )


def halt_shift(conn, shift_id, code, reason):
    conn.execute(
        """UPDATE rack_shifts
           SET status='halted', halt_code=%s, halt_reason=%s, updated_at=now()
           WHERE id=%s""",
        (code, reason[:500], shift_id),
    )


def insert_order(conn, *, shift_id, plan_id, plan_version, item_key, site, rack_type, actor_id):
    return conn.execute(
        f"""INSERT INTO rack_shift_orders
            (id, shift_id, plan_id, plan_version, item_key, site, rack_type, issued_by)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (plan_id, item_key) DO NOTHING
            RETURNING {ORDER_COLUMNS}""",
        (uuid4(), shift_id, plan_id, plan_version, item_key, site, rack_type, actor_id),
    ).fetchone()


def get_order(conn, order_id, lock=False):
    statement = f"SELECT {ORDER_COLUMNS} FROM rack_shift_orders WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (order_id,)).fetchone()


def list_orders(conn, shift_id):
    return conn.execute(
        f"SELECT {ORDER_COLUMNS} FROM rack_shift_orders WHERE shift_id=%s ORDER BY created_at, id",
        (shift_id,),
    ).fetchall()


def list_orders_for_plan(conn, plan_id):
    return conn.execute(
        f"SELECT {ORDER_COLUMNS} FROM rack_shift_orders WHERE plan_id=%s ORDER BY created_at, id",
        (plan_id,),
    ).fetchall()


def void_open_orders(conn, shift_id):
    return conn.execute(
        """UPDATE rack_shift_orders
           SET status='voided', voided_at=now()
           WHERE shift_id=%s AND status='issued'""",
        (shift_id,),
    ).rowcount


def list_fixed_picks(conn, shift_id):
    return conn.execute(
        """SELECT p.order_id, p.site, p.rack_type, p.picked_at
           FROM rack_pickups p
           WHERE p.shift_id=%s ORDER BY p.picked_at, p.id""",
        (shift_id,),
    ).fetchall()


def get_pickup_by_order(conn, order_id):
    return conn.execute(
        """SELECT id, order_id, shift_id, plan_id, site, rack_type, min_total_score,
                  plan_snapshot, idempotency_key, actor_id, picked_at
           FROM rack_pickups WHERE order_id=%s""",
        (order_id,),
    ).fetchone()


def insert_pickup(conn, *, pickup_id, order_id, shift_id, plan_id, site, rack_type,
                  min_total_score, snapshot, idempotency_key, actor_id):
    return conn.execute(
        """INSERT INTO rack_pickups
           (id, order_id, shift_id, plan_id, site, rack_type, min_total_score,
            plan_snapshot, idempotency_key, actor_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           RETURNING id, order_id, shift_id, plan_id, site, rack_type, min_total_score,
                     plan_snapshot, idempotency_key, actor_id, picked_at""",
        (pickup_id, order_id, shift_id, plan_id, site, rack_type, min_total_score,
         Jsonb(snapshot), idempotency_key, actor_id),
    ).fetchone()


def insert_ledger(conn, *, shift_id, rack_type, order_id, pickup_id):
    conn.execute(
        """INSERT INTO rack_inventory_ledger
           (shift_id, rack_type, order_id, pickup_id, delta)
           VALUES (%s,%s,%s,%s,-1)""",
        (shift_id, rack_type, order_id, pickup_id),
    )


def mark_order_picked(conn, order_id):
    conn.execute(
        "UPDATE rack_shift_orders SET status='picked', picked_at=now() WHERE id=%s",
        (order_id,),
    )


def picked_counts(conn, shift_id):
    rows = conn.execute(
        "SELECT rack_type, count(*) AS n FROM rack_inventory_ledger WHERE shift_id=%s GROUP BY rack_type",
        (shift_id,),
    ).fetchall()
    return {row["rack_type"]: int(row["n"]) for row in rows}
