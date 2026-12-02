-- Shift scheduling: leave-one-site-out robust plans, supplement intake,
-- pickup orders and an idempotent per-order inventory deduction ledger.

CREATE TABLE rack_shifts (
    id uuid PRIMARY KEY,
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
    run_id uuid NOT NULL REFERENCES runs(id),
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 2),
    budget integer NOT NULL CHECK (budget BETWEEN 0 AND 500),
    inventory jsonb NOT NULL CHECK (jsonb_typeof(inventory) = 'object'),
    status text NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'halted')),
    halt_code text,
    halt_reason text,
    current_plan_id uuid,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE rack_shift_supplements (
    id uuid PRIMARY KEY,
    shift_id uuid NOT NULL REFERENCES rack_shifts(id) ON DELETE CASCADE,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    seq bigint GENERATED ALWAYS AS IDENTITY,
    row_count integer NOT NULL CHECK (row_count BETWEEN 1 AND 5000),
    checksum char(64) NOT NULL,
    note text CHECK (note IS NULL OR char_length(note) <= 300),
    created_by uuid NOT NULL REFERENCES users(id),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (shift_id, dataset_id)
);

CREATE INDEX rack_supplements_shift_seq ON rack_shift_supplements (shift_id, seq);

CREATE TABLE rack_shift_plans (
    id uuid PRIMARY KEY,
    shift_id uuid NOT NULL REFERENCES rack_shifts(id) ON DELETE CASCADE,
    version integer NOT NULL CHECK (version >= 1),
    scorable boolean NOT NULL,
    dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 2),
    fold_count integer NOT NULL DEFAULT 0 CHECK (fold_count >= 0),
    placed_count integer NOT NULL DEFAULT 0 CHECK (placed_count >= 0),
    min_total_score double precision,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (shift_id, version)
);

CREATE INDEX rack_plans_shift_version ON rack_shift_plans (shift_id, version DESC);

-- The pointer is maintained by the service; no circular FK to plans here.
ALTER TABLE rack_shifts
    ADD CONSTRAINT rack_shifts_current_plan_fk
    FOREIGN KEY (current_plan_id) REFERENCES rack_shift_plans(id);

CREATE TABLE rack_shift_orders (
    id uuid PRIMARY KEY,
    shift_id uuid NOT NULL REFERENCES rack_shifts(id) ON DELETE CASCADE,
    plan_id uuid NOT NULL REFERENCES rack_shift_plans(id),
    plan_version integer NOT NULL,
    item_key text NOT NULL CHECK (char_length(item_key) BETWEEN 1 AND 96),
    site text NOT NULL,
    rack_type text NOT NULL,
    status text NOT NULL DEFAULT 'issued'
        CHECK (status IN ('issued', 'picked', 'voided')),
    issued_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    picked_at timestamptz,
    voided_at timestamptz,
    UNIQUE (plan_id, item_key)
);

CREATE INDEX rack_orders_shift_status ON rack_shift_orders (shift_id, status);
CREATE INDEX rack_orders_plan ON rack_shift_orders (plan_id);

CREATE TABLE rack_pickups (
    id uuid PRIMARY KEY,
    order_id uuid NOT NULL UNIQUE REFERENCES rack_shift_orders(id),
    shift_id uuid NOT NULL REFERENCES rack_shifts(id) ON DELETE CASCADE,
    plan_id uuid NOT NULL REFERENCES rack_shift_plans(id),
    site text NOT NULL,
    rack_type text NOT NULL,
    min_total_score double precision,
    plan_snapshot jsonb NOT NULL CHECK (jsonb_typeof(plan_snapshot) = 'object'),
    idempotency_key text,
    actor_id uuid NOT NULL REFERENCES users(id),
    picked_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE rack_inventory_ledger (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    shift_id uuid NOT NULL REFERENCES rack_shifts(id) ON DELETE CASCADE,
    rack_type text NOT NULL,
    order_id uuid NOT NULL UNIQUE REFERENCES rack_shift_orders(id),
    pickup_id uuid NOT NULL REFERENCES rack_pickups(id),
    delta integer NOT NULL DEFAULT -1 CHECK (delta = -1),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX rack_ledger_shift_rack ON rack_inventory_ledger (shift_id, rack_type);
