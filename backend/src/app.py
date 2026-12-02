from contextlib import asynccontextmanager
import logging

from typing import Annotated

from fastapi import Depends, FastAPI, Query

from src.cache import client
from src.config import settings
from src.database import migrate, pool
from src.domain import contract, decision
from src.enums import Role
from src.errors import configure_errors
from src.middleware import limit_body, request_context
from src.models import audit
from src.routes import auth, datasets, reviews, runs, shift_ops
from src.security import require


@asynccontextmanager
async def lifespan(_app):
    settings.validate()
    pool.open(wait=True)
    try:
        migrate()
        if settings.seed_demo:
            from scripts.seed_demo import seed
            try:
                seed()
            except Exception:
                logging.getLogger(__name__).exception("Demo seed failed")
        yield
    finally:
        client.close()
        pool.close()


app = FastAPI(title=contract.TITLE, description=contract.WORKFLOW, version="1.0.0", lifespan=lifespan, docs_url=None, redoc_url=None)
configure_errors(app)
app.middleware("http")(limit_body)
app.middleware("http")(request_context)
for router in (auth.router, datasets.router, runs.router, reviews.router):
    app.include_router(router, prefix="/api")
# Shift scheduling / orders / pickup: canonical resources plus the
# descriptive rack-pilot aliases used by the handoff documentation.
for prefix in ("/api/shifts", "/api/rack-pilot-shifts"):
    app.include_router(shift_ops.shifts_router, prefix=prefix)
for prefix in ("/api/orders", "/api/rack-pilot-orders"):
    app.include_router(shift_ops.orders_router, prefix=prefix)
# Run-nested creation aliases following the /api/runs/{id}/... convention.
app.include_router(shift_ops.run_shift_router, prefix="/api")


@app.get("/healthz", tags=["Operations"])
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1").fetchone()
    client.ping()
    return {"status": "healthy", "project": contract.SLUG, "postgres": "ready", "redis": "ready"}


@app.get("/api/workflow", tags=["Operations"])
def workflow():
    return {
        "project": contract.SLUG, "title": contract.TITLE, "method": contract.METHOD,
        "team": contract.TEAM, "workflow": contract.WORKFLOW, "downstream": contract.DOWNSTREAM,
        "resource": f"/api/{contract.RESOURCE}", "sample_file": contract.SAMPLE_FILE,
        "observation": contract.Observation.model_json_schema(),
        "parameters": contract.Parameters.model_json_schema(),
        "handoff_rule": decision.RULE, "handoff_route": "/api/runs/{run_id}/release/rack-pilot-placements",
        "shift_workflow": {
            "create_shift": "POST /api/shifts",
            "shift_detail": "GET /api/shifts/{shift_id}",
            "loso_preview": "POST /api/shifts/preview",
            "supplement_intake_and_replan": "POST /api/shifts/{shift_id}/supplements",
            "replan": "POST /api/shifts/{shift_id}/replan",
            "issue_orders": "POST /api/shifts/{shift_id}/orders",
            "list_orders": "GET /api/shifts/{shift_id}/orders",
            "pickup": "POST /api/orders/{order_id}/pickup",
            "order_readback": "GET /api/orders/{order_id}",
            "rule": "Approved CA dimensions are reused; leave-one-site-out recomputed match scores; "
                    "width-qualified rack types are scheduled by per-type inventory and shift budget, "
                    "maximizing placement count first and the minimum fold whole-shift total second; "
                    "unscorable holdout folds stop new orders; supplements trigger replan while picked "
                    "racks stay at origin and keep occupying inventory and score; pickup is idempotent "
                    "and returns the plan and minimum score captured at pickup.",
        },
    }


@app.get("/api/audit", tags=["Operations"])
def recent_audit(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    _user=Depends(require(Role.REVIEWER)),
):
    with pool.connection() as conn:
        return audit.recent(conn, limit)
