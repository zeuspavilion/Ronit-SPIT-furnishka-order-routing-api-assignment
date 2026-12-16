"""Pure deterministic order routing and scoring engine (no DB or API I/O)."""

from collections import Counter
from collections.abc import Sequence, Set as AbstractSet
from dataclasses import dataclass

from app.config import (
    DEPOTS,
    FLOAT_TOLERANCE,
    HMV_GVW_THRESHOLD_KG,
    MAX_DAILY_HOURS,
    MAX_PICKUP_DISTANCE_KM,
)
from app.geo import TripMetrics, calculate_trip_metrics, haversine_km
from app.schemas import (
    DriverRecord,
    OrderInput,
    RoutingFailureReason,
    RoutingFailureResult,
    RoutingResult,
    RoutingSuccessResult,
    ScoreBreakdown,
    TruckRecord,
)

# Heuristic scoring weights (sum = 1.0)
WEIGHT_FIT = 0.35
WEIGHT_SPECIALIZATION = 0.25
WEIGHT_DISTANCE = 0.20
WEIGHT_DRIVER = 0.20


@dataclass(frozen=True)
class _ScoredCandidate:
    driver: DriverRecord
    truck: TruckRecord
    trip: TripMetrics
    breakdown: ScoreBreakdown


def _evaluate_pair_rules(
    order: OrderInput,
    driver: DriverRecord,
    truck: TruckRecord,
    trip: TripMetrics,
    reserved_driver_ids: AbstractSet[str],
    reserved_truck_ids: AbstractSet[str],
) -> list[str]:
    """Return list of hard-rule codes violated by (driver, truck) for order. Empty if valid."""
    failures: list[str] = []

    # Rule 6: Same depot
    if driver.depot != truck.depot:
        failures.append("SAME_DEPOT")

    # Rule 1: Availability (status, on_duty, and not actively reserved)
    if (
        truck.status != "available"
        or not driver.on_duty
        or driver.driver_id in reserved_driver_ids
        or truck.truck_id in reserved_truck_ids
    ):
        failures.append("AVAILABILITY")

    # Rule 2: Capacity (weight & volume)
    if (
        truck.capacity_kg + FLOAT_TOLERANCE < order.weight_kg
        or truck.capacity_m3 + FLOAT_TOLERANCE < order.volume_m3
    ):
        failures.append("CAPACITY")

    # Rule 3: Temperature control
    if order.temp_controlled and not truck.refrigerated:
        failures.append("REFRIGERATION")

    # Rule 4: Hazmat (truck approval AND driver certification)
    if order.hazmat and not (truck.hazmat_approved and driver.hazmat_certified):
        failures.append("HAZMAT")

    # Rule 5: Heavy vehicle licence when GVW > 7500 kg
    if truck.gvw_kg > HMV_GVW_THRESHOLD_KG + FLOAT_TOLERANCE and driver.licence_class != "HMV":
        failures.append("HMV_LICENCE")

    # Rule 7: Driver daily hours <= 9.0h
    if driver.hours_driven_today + trip.estimated_hours > MAX_DAILY_HOURS + FLOAT_TOLERANCE:
        failures.append("DAILY_HOURS")

    # Rule 8: Depot-to-pickup <= 100.0 km
    if trip.depot_to_pickup_km > MAX_PICKUP_DISTANCE_KM + FLOAT_TOLERANCE:
        failures.append("PICKUP_RADIUS")

    return failures


def _score_pair_exact(
    order: OrderInput,
    driver: DriverRecord,
    truck: TruckRecord,
    trip: TripMetrics,
) -> tuple[ScoreBreakdown, float]:
    """Return rounded ScoreBreakdown for display and unrounded total_score for sorting."""
    weight_waste = max(0.0, (truck.capacity_kg - order.weight_kg) / truck.capacity_kg)
    volume_waste = max(0.0, (truck.capacity_m3 - order.volume_m3) / truck.capacity_m3)
    fit_cost = 0.5 * (weight_waste + volume_waste)

    unneeded_reefer = 1.0 if (truck.refrigerated and not order.temp_controlled) else 0.0
    unneeded_truck_hazmat = 1.0 if (truck.hazmat_approved and not order.hazmat) else 0.0
    unneeded_driver_hazmat = 1.0 if (driver.hazmat_certified and not order.hazmat) else 0.0
    unneeded_hmv = (
        1.0
        if (driver.licence_class == "HMV" and truck.gvw_kg <= HMV_GVW_THRESHOLD_KG + FLOAT_TOLERANCE)
        else 0.0
    )
    specialization_cost = (
        unneeded_reefer + unneeded_truck_hazmat + unneeded_driver_hazmat + unneeded_hmv
    ) / 4.0

    distance_cost = min(1.0, max(0.0, trip.depot_to_pickup_km / MAX_PICKUP_DISTANCE_KM))

    if order.priority == "express":
        driver_cost = (5.0 - driver.rating) / 4.0
    else:
        rating_preservation = (driver.rating - 1.0) / 4.0
        workload_ratio = min(1.0, driver.hours_driven_today / MAX_DAILY_HOURS)
        driver_cost = 0.5 * rating_preservation + 0.5 * workload_ratio

    total_score = (
        WEIGHT_FIT * fit_cost
        + WEIGHT_SPECIALIZATION * specialization_cost
        + WEIGHT_DISTANCE * distance_cost
        + WEIGHT_DRIVER * driver_cost
    )

    breakdown = ScoreBreakdown(
        fit_cost=round(fit_cost, 4),
        specialization_cost=round(specialization_cost, 4),
        distance_cost=round(distance_cost, 4),
        driver_cost=round(driver_cost, 4),
        total_score=round(total_score, 4),
    )
    return breakdown, total_score


def _build_selection_reason(
    order: OrderInput,
    candidate: _ScoredCandidate,
) -> str:
    """Generate a human-readable explanation from actual evaluated metrics."""
    d = candidate.driver
    t = candidate.truck
    trip = candidate.trip
    remaining_before = MAX_DAILY_HOURS - d.hours_driven_today
    remaining_after = remaining_before - trip.estimated_hours
    weight_util = (order.weight_kg / t.capacity_kg) * 100.0
    vol_util = (order.volume_m3 / t.capacity_m3) * 100.0

    return (
        f"Selected depot {d.depot} ({trip.depot_to_pickup_km:.2f} km to pickup, "
        f"{trip.total_distance_km:.2f} km total, {trip.estimated_hours:.2f} h); "
        f"truck {t.truck_id} ({t.type}, {weight_util:.1f}% weight / {vol_util:.1f}% volume utilized); "
        f"driver {d.driver_id} ({d.licence_class}, rating {d.rating:.1f}, "
        f"{remaining_after:.2f} h daily margin remaining for {order.priority} priority); "
        f"score={candidate.breakdown.total_score:.4f}."
    )


def _diagnose_failure(
    order: OrderInput,
    reachable_depots: list[str],
    drivers_by_depot: dict[str, list[DriverRecord]],
    trucks_by_depot: dict[str, list[TruckRecord]],
    reserved_driver_ids: AbstractSet[str],
    reserved_truck_ids: AbstractSet[str],
    rule_counts: Counter[str],
    same_depot_pairs: int,
    trips_by_depot: dict[str, TripMetrics],
) -> list[RoutingFailureReason]:
    """Produce accurate failure diagnostics distinguishing fleet-wide blockers from pair rejections."""
    reasons: list[RoutingFailureReason] = []

    reachable_trucks = [t for dep in reachable_depots for t in trucks_by_depot[dep]]
    reachable_drivers = [d for dep in reachable_depots for d in drivers_by_depot[dep]]

    avail_trucks = [
        t for t in reachable_trucks if t.status == "available" and t.truck_id not in reserved_truck_ids
    ]
    avail_drivers = [
        d for d in reachable_drivers if d.on_duty and d.driver_id not in reserved_driver_ids
    ]

    if not avail_trucks:
        reasons.append(
            RoutingFailureReason(
                code="NO_AVAILABLE_TRUCK",
                message=f"No available unreserved trucks at reachable depots ({', '.join(reachable_depots)}).",
                rejected_pairs=rule_counts.get("AVAILABILITY", 0),
            )
        )
    if not avail_drivers:
        reasons.append(
            RoutingFailureReason(
                code="NO_AVAILABLE_DRIVER",
                message=f"No on-duty unreserved drivers at reachable depots ({', '.join(reachable_depots)}).",
                rejected_pairs=rule_counts.get("AVAILABILITY", 0),
            )
        )

    if reachable_trucks:
        max_kg = max(t.capacity_kg for t in reachable_trucks)
        max_m3 = max(t.capacity_m3 for t in reachable_trucks)
        if max_kg + FLOAT_TOLERANCE < order.weight_kg or max_m3 + FLOAT_TOLERANCE < order.volume_m3:
            reasons.append(
                RoutingFailureReason(
                    code="CAPACITY_EXCEEDED",
                    message=(
                        f"Order ({order.weight_kg} kg, {order.volume_m3} m3) exceeds maximum truck "
                        f"capacity at reachable depots (max {max_kg} kg, {max_m3} m3)."
                    ),
                    rejected_pairs=rule_counts.get("CAPACITY", 0),
                )
            )
        if order.temp_controlled and not any(t.refrigerated for t in reachable_trucks):
            reasons.append(
                RoutingFailureReason(
                    code="REFRIGERATION_REQUIRED",
                    message="Order requires temperature control, but no refrigerated truck exists at reachable depots.",
                    rejected_pairs=rule_counts.get("REFRIGERATION", 0),
                )
            )

    if order.hazmat and (
        not any(t.hazmat_approved for t in reachable_trucks)
        or not any(d.hazmat_certified for d in reachable_drivers)
    ):
        reasons.append(
            RoutingFailureReason(
                code="HAZMAT_REQUIRED",
                message="Order is hazmat, but reachable depots lack hazmat-approved trucks or hazmat-certified drivers.",
                rejected_pairs=rule_counts.get("HAZMAT", 0),
            )
        )

    if reachable_drivers and all(
        d.hours_driven_today + trips_by_depot[d.depot].estimated_hours > MAX_DAILY_HOURS + FLOAT_TOLERANCE
        for d in reachable_drivers
    ):
        min_trip_h = min(trips_by_depot[dep].estimated_hours for dep in reachable_depots)
        reasons.append(
            RoutingFailureReason(
                code="DAILY_HOURS_EXCEEDED",
                message=(
                    f"Estimated trip duration (min {min_trip_h:.2f} h) exceeds remaining daily hours "
                    f"(9.0 h limit) for all drivers at reachable depots."
                ),
                rejected_pairs=rule_counts.get("DAILY_HOURS", 0),
            )
        )

    # Fallback: if no single fleet-wide blocker explains it, combinations across rules failed
    if not reasons:
        for code, count in sorted(rule_counts.items(), key=lambda x: (-x[1], x[0])):
            reasons.append(
                RoutingFailureReason(
                    code=code,
                    message=f"{count} of {same_depot_pairs} same-depot candidate pair(s) failed {code}.",
                    rejected_pairs=count,
                )
            )

    return reasons


def route_order(
    order: OrderInput,
    drivers: Sequence[DriverRecord],
    trucks: Sequence[TruckRecord],
    reserved_driver_ids: AbstractSet[str] = frozenset(),
    reserved_truck_ids: AbstractSet[str] = frozenset(),
) -> RoutingResult:
    """Evaluate all hard rules and select the lowest-cost valid (driver, truck) pair."""
    if not drivers:
        return RoutingFailureResult(
            order_id=order.order_id,
            total_drivers_evaluated=0,
            total_trucks_evaluated=len(trucks),
            same_depot_pairs_evaluated=0,
            failure_reasons=[
                RoutingFailureReason(code="EMPTY_DRIVER_POOL", message="No drivers available in fleet pool.")
            ],
            summary="Cannot route order: driver pool is empty.",
        )

    if not trucks:
        return RoutingFailureResult(
            order_id=order.order_id,
            total_drivers_evaluated=len(drivers),
            total_trucks_evaluated=0,
            same_depot_pairs_evaluated=0,
            failure_reasons=[
                RoutingFailureReason(code="EMPTY_TRUCK_POOL", message="No trucks available in fleet pool.")
            ],
            summary="Cannot route order: truck pool is empty.",
        )

    trips_by_depot = {
        depot: calculate_trip_metrics(
            depot, order.pickup_lat, order.pickup_lon, order.drop_lat, order.drop_lon
        )
        for depot in DEPOTS
    }
    reachable_depots = [
        depot
        for depot, trip in trips_by_depot.items()
        if trip.depot_to_pickup_km <= MAX_PICKUP_DISTANCE_KM + FLOAT_TOLERANCE
    ]

    if not reachable_depots:
        nearest_depot, nearest_dist = min(
            (
                (dep, haversine_km(coords[0], coords[1], order.pickup_lat, order.pickup_lon))
                for dep, coords in DEPOTS.items()
            ),
            key=lambda item: item[1],
        )
        return RoutingFailureResult(
            order_id=order.order_id,
            total_drivers_evaluated=len(drivers),
            total_trucks_evaluated=len(trucks),
            same_depot_pairs_evaluated=0,
            failure_reasons=[
                RoutingFailureReason(
                    code="PICKUP_RADIUS",
                    message=(
                        f"Pickup is {nearest_dist:.2f} km from nearest depot ({nearest_depot}), "
                        f"exceeding the {MAX_PICKUP_DISTANCE_KM:.0f} km limit."
                    ),
                )
            ],
            summary=f"Pickup location is outside the {MAX_PICKUP_DISTANCE_KM:.0f} km service radius of all depots.",
        )

    drivers_by_depot: dict[str, list[DriverRecord]] = {dep: [] for dep in DEPOTS}
    for d in drivers:
        drivers_by_depot[d.depot].append(d)

    trucks_by_depot: dict[str, list[TruckRecord]] = {dep: [] for dep in DEPOTS}
    for t in trucks:
        trucks_by_depot[t.depot].append(t)

    valid_candidates: list[tuple[float, _ScoredCandidate]] = []
    rule_counts: Counter[str] = Counter()
    same_depot_pairs = 0

    for depot in reachable_depots:
        trip = trips_by_depot[depot]
        for driver in drivers_by_depot[depot]:
            for truck in trucks_by_depot[depot]:
                same_depot_pairs += 1
                violations = _evaluate_pair_rules(
                    order, driver, truck, trip, reserved_driver_ids, reserved_truck_ids
                )
                if violations:
                    for code in violations:
                        rule_counts[code] += 1
                    continue

                breakdown, exact_score = _score_pair_exact(order, driver, truck, trip)
                valid_candidates.append(
                    (exact_score, _ScoredCandidate(driver=driver, truck=truck, trip=trip, breakdown=breakdown))
                )

    if not valid_candidates:
        reasons = _diagnose_failure(
            order=order,
            reachable_depots=reachable_depots,
            drivers_by_depot=drivers_by_depot,
            trucks_by_depot=trucks_by_depot,
            reserved_driver_ids=reserved_driver_ids,
            reserved_truck_ids=reserved_truck_ids,
            rule_counts=rule_counts,
            same_depot_pairs=same_depot_pairs,
            trips_by_depot=trips_by_depot,
        )
        return RoutingFailureResult(
            order_id=order.order_id,
            total_drivers_evaluated=len(drivers),
            total_trucks_evaluated=len(trucks),
            same_depot_pairs_evaluated=same_depot_pairs,
            failure_reasons=reasons,
            summary=f"No valid driver-truck pair found across {same_depot_pairs} same-depot candidate(s).",
        )

    _, best = min(
        valid_candidates,
        key=lambda item: (
            item[0],
            item[1].trip.estimated_hours,
            item[1].driver.driver_id,
            item[1].truck.truck_id,
        ),
    )

    return RoutingSuccessResult(
        order_id=order.order_id,
        depot=best.driver.depot,
        driver=best.driver,
        truck=best.truck,
        depot_to_pickup_km=round(best.trip.depot_to_pickup_km, 3),
        pickup_to_drop_km=round(best.trip.pickup_to_drop_km, 3),
        total_distance_km=round(best.trip.total_distance_km, 3),
        estimated_hours=round(best.trip.estimated_hours, 3),
        score=best.breakdown.total_score,
        score_breakdown=best.breakdown,
        reason=_build_selection_reason(order, best),
    )
