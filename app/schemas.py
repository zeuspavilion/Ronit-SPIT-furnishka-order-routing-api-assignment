"""Pydantic v2 request, domain, and response schemas for the Order Routing API."""

import re
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field, StrictBool, field_validator

ORDER_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

PriorityType = Literal["express", "standard"]
DepotType = Literal["DEL", "BOM", "BLR", "HYD"]
LicenceClassType = Literal["LMV", "HMV"]
TruckStatusType = Literal["available", "maintenance"]
AssignmentStatusType = Literal["assigned", "completed", "cancelled"]
FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]


def _require_non_empty_text(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"'{field_name}' must be a non-empty string")
    return stripped


class OrderInput(BaseModel):
    """Validated incoming delivery order."""

    order_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="URL-safe order identifier (ASCII letters, digits, underscores, hyphens; max 128 chars)",
    )
    customer: str = Field(..., min_length=1, description="Customer label")
    pickup_lat: FiniteFloat = Field(..., ge=-90.0, le=90.0)
    pickup_lon: FiniteFloat = Field(..., ge=-180.0, le=180.0)
    drop_lat: FiniteFloat = Field(..., ge=-90.0, le=90.0)
    drop_lon: FiniteFloat = Field(..., ge=-180.0, le=180.0)
    weight_kg: FiniteFloat = Field(..., gt=0.0)
    volume_m3: FiniteFloat = Field(..., gt=0.0)
    temp_controlled: StrictBool
    hazmat: StrictBool
    priority: PriorityType

    @field_validator("order_id")
    @classmethod
    def validate_order_id(cls, value: str) -> str:
        stripped = _require_non_empty_text(value, "order_id")
        if not ORDER_ID_PATTERN.fullmatch(stripped):
            raise ValueError(
                "'order_id' must be 1-128 URL-safe characters (ASCII letters, digits, '_' or '-')"
            )
        return stripped

    @field_validator("customer")
    @classmethod
    def validate_customer(cls, value: str) -> str:
        return _require_non_empty_text(value, "customer")

    @field_validator(
        "pickup_lat",
        "pickup_lon",
        "drop_lat",
        "drop_lon",
        "weight_kg",
        "volume_m3",
        mode="before",
    )
    @classmethod
    def reject_boolean_numbers(cls, value, info):
        if isinstance(value, bool):
            raise ValueError(f"'{info.field_name}' must be a number, not a boolean")
        return value


class DriverRecord(BaseModel):
    """Validated driver representation."""

    driver_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    licence_class: LicenceClassType
    hazmat_certified: StrictBool
    depot: DepotType
    hours_driven_today: FiniteFloat = Field(..., ge=0.0)
    on_duty: StrictBool
    rating: FiniteFloat = Field(..., ge=1.0, le=5.0)
    available: StrictBool | None = None


class TruckRecord(BaseModel):
    """Validated truck representation."""

    truck_id: str = Field(..., min_length=1)
    type: str = Field(..., min_length=1)
    capacity_kg: FiniteFloat = Field(..., gt=0.0)
    capacity_m3: FiniteFloat = Field(..., gt=0.0)
    gvw_kg: FiniteFloat = Field(..., gt=0.0)
    refrigerated: StrictBool
    hazmat_approved: StrictBool
    depot: DepotType
    status: TruckStatusType
    available: StrictBool | None = None


class ScoreBreakdown(BaseModel):
    """Normalized cost components (lower is better)."""

    fit_cost: float
    specialization_cost: float
    distance_cost: float
    driver_cost: float
    total_score: float


class RoutingFailureReason(BaseModel):
    """Structured explanation for why routing did not succeed."""

    code: str
    message: str
    rejected_pairs: int = 0


class RoutingSuccessResult(BaseModel):
    """Successful routing decision with full explainability."""

    status: Literal["routed"] = "routed"
    order_id: str
    depot: DepotType
    driver: DriverRecord
    truck: TruckRecord
    depot_to_pickup_km: float
    pickup_to_drop_km: float
    total_distance_km: float
    estimated_hours: float
    score: float
    score_breakdown: ScoreBreakdown
    reason: str


class RoutingFailureResult(BaseModel):
    """Unroutable order response with rule-level diagnostics."""

    status: Literal["unroutable"] = "unroutable"
    order_id: str
    total_drivers_evaluated: int
    total_trucks_evaluated: int
    same_depot_pairs_evaluated: int
    failure_reasons: list[RoutingFailureReason]
    summary: str


RoutingResult = Annotated[
    Union[RoutingSuccessResult, RoutingFailureResult],
    Field(discriminator="status"),
]


class HealthResponse(BaseModel):
    """Service health check response."""

    status: Literal["ok"] = "ok"
    service: str


class ErrorResponse(BaseModel):
    """Standard error response body."""

    detail: str


class AssignmentRecord(BaseModel):
    """Persisted assignment with full-precision routing snapshot and lifecycle state."""

    status: Literal["routed"] = "routed"
    order_id: str
    customer: str
    priority: PriorityType
    assignment_status: AssignmentStatusType
    depot: DepotType
    driver: DriverRecord
    truck: TruckRecord
    depot_to_pickup_km: float
    pickup_to_drop_km: float
    total_distance_km: float
    estimated_hours: float
    score: float
    score_breakdown: ScoreBreakdown
    reason: str
    idempotent_replay: bool = False
    created_at: str
    updated_at: str


class BatchItemResult(BaseModel):
    """Per-order outcome inside a batch routing call, preserving original input index."""

    index: int
    order_id: str | None = None
    outcome: Literal["routed", "unroutable", "invalid_input", "conflict"]
    assignment: AssignmentRecord | None = None
    failure: RoutingFailureResult | None = None
    error: str | None = None


class BatchRoutingResponse(BaseModel):
    """Summary and ordered per-item results for batch routing."""

    total: int
    routed_count: int
    unroutable_count: int
    invalid_count: int
    conflict_count: int
    results: list[BatchItemResult]
