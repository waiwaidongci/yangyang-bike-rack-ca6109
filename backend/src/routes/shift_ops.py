"""HTTP surface for the shift scheduling, supplement and pickup workflow.

Routers use resource-relative paths so they can be mounted under both the
canonical ``/api/shifts`` prefix and the descriptive
``/api/rack-pilot-shifts`` alias.
"""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.enums import Role
from src.schemas.shift import (
    OrderIssueInput,
    PlanPreviewInput,
    ShiftCreate,
    ShiftCreateForRun,
    SupplementInput,
)
from src.security import current_user, require
from src.services import shift_ops

shifts_router = APIRouter(tags=["Shift scheduling and pickup"])
orders_router = APIRouter(tags=["Shift orders and rack pickup"])
run_shift_router = APIRouter(tags=["Shift scheduling and pickup"])


@shifts_router.post("")
def create_shift(data: ShiftCreate, user=Depends(require(Role.ANALYST))):
    return shift_ops.create_shift(user["id"], data)


@shifts_router.get("")
def list_shifts(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return shift_ops.list_shifts(limit, offset)


@shifts_router.post("/preview")
def preview_plan(data: PlanPreviewInput, user=Depends(require(Role.ANALYST))):
    return shift_ops.preview_plan(user["id"], data)


@shifts_router.get("/{shift_id}")
def get_shift(shift_id: UUID, _user=Depends(current_user)):
    return shift_ops.get_shift(shift_id)


@shifts_router.post("/{shift_id}/supplements")
def record_supplement(
    shift_id: UUID,
    data: SupplementInput,
    user=Depends(require(Role.ANALYST)),
):
    return shift_ops.record_supplement(shift_id, user["id"], data)


@shifts_router.post("/{shift_id}/replan")
def replan(shift_id: UUID, user=Depends(require(Role.ANALYST))):
    return shift_ops.replan(shift_id, user["id"])


@shifts_router.post("/{shift_id}/orders")
def issue_orders(
    shift_id: UUID,
    data: OrderIssueInput | None = None,
    user=Depends(require(Role.ANALYST)),
):
    return shift_ops.issue_orders(shift_id, user["id"], data.item_keys if data is not None else None)


@shifts_router.get("/{shift_id}/orders")
def list_orders(shift_id: UUID, _user=Depends(current_user)):
    return shift_ops.list_orders(shift_id)


@shifts_router.get("/{shift_id}/orders/{order_id}")
def get_order_nested(shift_id: UUID, order_id: UUID, _user=Depends(current_user)):
    return shift_ops.get_order(order_id, expected_shift_id=shift_id)


@shifts_router.post("/{shift_id}/orders/{order_id}/pickup")
def pickup_order_nested(
    shift_id: UUID,
    order_id: UUID,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)
    ] = None,
    user=Depends(require(Role.ANALYST)),
):
    return shift_ops.pickup_order(
        order_id, user["id"], idempotency_key, expected_shift_id=shift_id
    )


@orders_router.get("/{order_id}")
def get_order(order_id: UUID, _user=Depends(current_user)):
    return shift_ops.get_order(order_id)


@orders_router.post("/{order_id}/pickup")
def pickup_order(
    order_id: UUID,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)
    ] = None,
    user=Depends(require(Role.ANALYST)),
):
    return shift_ops.pickup_order(order_id, user["id"], idempotency_key)


@run_shift_router.post("/runs/{run_id}/shifts")
@run_shift_router.post("/runs/{run_id}/rack-pilot-shifts")
def create_shift_for_run(
    run_id: UUID,
    data: ShiftCreateForRun,
    user=Depends(require(Role.ANALYST)),
):
    payload = ShiftCreate(
        name=data.name, run_id=run_id, budget=data.budget, inventory=data.inventory
    )
    return shift_ops.create_shift(user["id"], payload)
