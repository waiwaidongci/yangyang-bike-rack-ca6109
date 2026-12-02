"""Request/response structures for the shift scheduling and pickup workflow."""
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.domain.contract import Observation


class ShiftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    run_id: UUID
    budget: int = Field(ge=0, le=500)
    inventory: dict[str, int] = Field(default_factory=dict)


class ShiftCreateForRun(BaseModel):
    """Shift creation when the approved run is supplied via the URL path."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    budget: int = Field(ge=0, le=500)
    inventory: dict[str, int] = Field(default_factory=dict)


class PlanPreviewInput(ShiftCreate):
    # A stateless preview does not create a shift, so its display name is optional.
    name: str | None = Field(default=None, min_length=1, max_length=120)
    supplement_dataset_ids: list[UUID] = Field(default_factory=list, max_length=100)


class SupplementInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    dataset_id: UUID | None = None
    name: str | None = Field(default=None, min_length=3, max_length=120, pattern=r"^[^/\\]+$")
    rows: list[Observation] | None = Field(default=None, min_length=1, max_length=5000)
    note: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _exactly_one_source(self):
        if (self.dataset_id is None) == (self.rows is None):
            raise ValueError("Provide exactly one of dataset_id or inline rows.")
        if self.rows is not None and not self.name:
            raise ValueError("Inline supplement rows require a unique batch name.")
        return self


class OrderIssueInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_keys: list[str] | None = Field(default=None, max_length=100)
