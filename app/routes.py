"""Thin FastAPI router exposing the nine mandatory Order Routing API endpoints."""

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Query, Request

from app import service
from app.schemas import (
    AssignmentRecord,
    AssignmentStatusType,
    BatchRoutingResponse,
    DriverRecord,
    ErrorResponse,
    HealthResponse,
    OrderInput,
    RoutingFailureResult,
    TruckRecord,
)

router = APIRouter()

ORDER_EXAMPLES = {
    "standard": {
        "summary": "Standard order (Delhi)",
        "value": {
            "order_id": "O_STD_001",
            "customer": "Customer 01",
            "pickup_lat": 28.61,
            "pickup_lon": 77.21,
            "drop_lat": 28.70,
            "drop_lon": 77.10,
            "weight_kg": 300,
            "volume_m3": 1.5,
            "temp_controlled": False,
            "hazmat": False,
            "priority": "standard",
        },
    },
    "express": {
        "summary": "Express order (Bengaluru)",
        "value": {
            "order_id": "O_EXP_001",
            "customer": "Customer 05",
            "pickup_lat": 12.97,
            "pickup_lon": 77.59,
            "drop_lat": 13.05,
            "drop_lon": 77.65,
            "weight_kg": 450,
            "volume_m3": 2.2,
            "temp_controlled": False,
            "hazmat": False,
            "priority": "express",
        },
    },
    "temp_controlled": {
        "summary": "Temperature-controlled order (Mumbai)",
        "value": {
            "order_id": "O_TEMP_001",
            "customer": "Customer 13",
            "pickup_lat": 19.0625,
            "pickup_lon": 72.8046,
            "drop_lat": 19.8629,
            "drop_lon": 73.0565,
            "weight_kg": 2704,
            "volume_m3": 17.0,
            "temp_controlled": True,
            "hazmat": False,
            "priority": "standard",
        },
    },
    "hazmat": {
        "summary": "Hazmat order (Delhi)",
        "value": {
            "order_id": "O_HAZ_001",
            "customer": "Customer 09",
            "pickup_lat": 28.6139,
            "pickup_lon": 77.2090,
            "drop_lat": 28.5355,
            "drop_lon": 77.3910,
            "weight_kg": 1200,
            "volume_m3": 6.0,
            "temp_controlled": False,
            "hazmat": True,
            "priority": "express",
        },
    },
    "unroutable_oversized": {
        "summary": "Unroutable oversized order (exceeds 7000 kg max)",
        "value": {
            "order_id": "O0026",
            "customer": "Customer 03",
            "pickup_lat": 28.61,
            "pickup_lon": 77.21,
            "drop_lat": 28.70,
            "drop_lon": 77.10,
            "weight_kg": 9000,
            "volume_m3": 30.0,
            "temp_controlled": False,
            "hazmat": False,
            "priority": "standard",
        },
    },
}

BATCH_EXAMPLES = {
    "mixed_batch": {
        "summary": "Mixed valid, express, and oversized orders",
        "value": [
            ORDER_EXAMPLES["standard"]["value"],
            ORDER_EXAMPLES["express"]["value"],
            ORDER_EXAMPLES["unroutable_oversized"]["value"],
        ],
    }
}


def _db_path(request: Request) -> Path:
    return request.app.state.db_path


@router.get(
    "/health",
    response_model=HealthResponse,
    tags=["Health"],
    summary="Service health check",
)
def health_check() -> HealthResponse:
    """Return service liveness status."""
    return HealthResponse(status="ok", service="Furnishka Order Routing API")


@router.get(
    "/drivers",
    response_model=list[DriverRecord],
    tags=["Fleet"],
    summary="List drivers",
)
def get_drivers(
    request: Request,
    available: bool | None = Query(
        default=None,
        description="If true, return only on-duty drivers not assigned to an active order.",
    ),
) -> list[DriverRecord]:
    """List fleet drivers with real-time availability."""
    return service.list_drivers(available_only=bool(available), db_path=_db_path(request))


@router.get(
    "/trucks",
    response_model=list[TruckRecord],
    tags=["Fleet"],
    summary="List trucks",
)
def get_trucks(
    request: Request,
    available: bool | None = Query(
        default=None,
        description="If true, return only available trucks not assigned to an active order.",
    ),
) -> list[TruckRecord]:
    """List fleet trucks with real-time availability."""
    return service.list_trucks(available_only=bool(available), db_path=_db_path(request))


@router.post(
    "/orders/route",
    response_model=AssignmentRecord | RoutingFailureResult,
    tags=["Routing"],
    summary="Route a single order",
    responses={
        409: {"model": ErrorResponse, "description": "Order ID reused with a conflicting payload"},
        503: {"model": ErrorResponse, "description": "Temporary database lock contention"},
    },
)
def route_single_order(
    request: Request,
    order: OrderInput = Body(..., openapi_examples=ORDER_EXAMPLES),
) -> AssignmentRecord | RoutingFailureResult:
    """Validate and atomically route a single order, or return rule-level failure diagnostics."""
    return service.route_order(order, db_path=_db_path(request))


@router.post(
    "/orders/route-batch",
    response_model=BatchRoutingResponse,
    tags=["Routing"],
    summary="Route a batch of orders",
    responses={
        503: {"model": ErrorResponse, "description": "Temporary database lock contention"},
    },
)
def route_order_batch(
    request: Request,
    orders: list[dict[str, Any]] = Body(..., openapi_examples=BATCH_EXAMPLES),
) -> BatchRoutingResponse:
    """Validate each order independently and route in deterministic priority order."""
    return service.route_batch(orders, db_path=_db_path(request))


@router.get(
    "/assignments",
    response_model=list[AssignmentRecord],
    tags=["Assignments"],
    summary="List assignments",
)
def list_all_assignments(
    request: Request,
    status: AssignmentStatusType | None = Query(
        default=None,
        description="Optional filter by assignment lifecycle status.",
    ),
) -> list[AssignmentRecord]:
    """List persisted order assignments."""
    return service.list_assignments(status=status, db_path=_db_path(request))


@router.get(
    "/assignments/{order_id}",
    response_model=AssignmentRecord,
    tags=["Assignments"],
    summary="Get assignment by order ID",
    responses={404: {"model": ErrorResponse, "description": "Assignment not found"}},
)
def get_single_assignment(request: Request, order_id: str) -> AssignmentRecord:
    """Fetch a single assignment by order ID."""
    return service.get_assignment(order_id, db_path=_db_path(request))


@router.delete(
    "/assignments/{order_id}",
    response_model=AssignmentRecord,
    tags=["Assignments"],
    summary="Cancel an assignment",
    responses={
        404: {"model": ErrorResponse, "description": "Assignment not found"},
        409: {"model": ErrorResponse, "description": "Completed assignment cannot be cancelled"},
        503: {"model": ErrorResponse, "description": "Temporary database lock contention"},
    },
)
def delete_assignment(request: Request, order_id: str) -> AssignmentRecord:
    """Cancel an active assignment and release driver and truck."""
    return service.cancel_assignment(order_id, db_path=_db_path(request))


@router.post(
    "/assignments/{order_id}/complete",
    response_model=AssignmentRecord,
    tags=["Assignments"],
    summary="Complete an assignment",
    responses={
        404: {"model": ErrorResponse, "description": "Assignment not found"},
        409: {"model": ErrorResponse, "description": "Cancelled assignment cannot be completed"},
        503: {"model": ErrorResponse, "description": "Temporary database lock contention"},
    },
)
def post_complete_assignment(request: Request, order_id: str) -> AssignmentRecord:
    """Mark an assignment completed, add estimated hours to driver, and release resources."""
    return service.complete_assignment(order_id, db_path=_db_path(request))
