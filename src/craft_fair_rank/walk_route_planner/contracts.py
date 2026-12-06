"""Contracts for walkable final-route sequencing under closing, dwell, and cross-zone costs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class WalkRouteStop:
    """One feasible stop on the walkable final itinerary with cumulative timing ledger."""

    stop_index: int
    booth_id: str
    craft_category: str
    zone_code: str
    final_rank: int
    booth_value: float
    walk_from_previous_min: float
    dwell_minutes: float
    cumulative_walk_min: float
    arrival_minute: float
    closing_in_minutes: float
    arrival_slack_min: float
    cross_zone: bool
    insertion_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "stop_index": self.stop_index,
            "booth_id": self.booth_id,
            "craft_category": self.craft_category,
            "zone_code": self.zone_code,
            "final_rank": self.final_rank,
            "booth_value": self.booth_value,
            "walk_from_previous_min": self.walk_from_previous_min,
            "dwell_minutes": self.dwell_minutes,
            "cumulative_walk_min": self.cumulative_walk_min,
            "arrival_minute": self.arrival_minute,
            "closing_in_minutes": self.closing_in_minutes,
            "arrival_slack_min": self.arrival_slack_min,
            "cross_zone": self.cross_zone,
            "insertion_score": self.insertion_score,
        }


@dataclass(frozen=True)
class WalkRouteDeferred:
    """Booth that could not be embedded into a walkable route, with the blocking reason."""

    booth_id: str
    craft_category: str
    zone_code: str
    final_rank: int
    reason_code: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "booth_id": self.booth_id,
            "craft_category": self.craft_category,
            "zone_code": self.zone_code,
            "final_rank": self.final_rank,
            "reason_code": self.reason_code,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class WalkRoutePlan:
    """Deterministic walkable final itinerary with full timing ledger and cross-zone audit."""

    visitor_id: str
    edition_id: str
    origin_zone: str
    default_dwell_minutes: float
    browse_buffer_minutes: float
    cross_zone_penalty_min: float
    stops: tuple[WalkRouteStop, ...]
    deferred: tuple[WalkRouteDeferred, ...]
    total_walk_minutes: float
    total_elapsed_minutes: float
    cross_zone_transitions: int
    closing_feasible: bool
    route_digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "visitor_id": self.visitor_id,
            "edition_id": self.edition_id,
            "origin_zone": self.origin_zone,
            "default_dwell_minutes": self.default_dwell_minutes,
            "browse_buffer_minutes": self.browse_buffer_minutes,
            "cross_zone_penalty_min": self.cross_zone_penalty_min,
            "stops": [s.to_dict() for s in self.stops],
            "deferred": [d.to_dict() for d in self.deferred],
            "total_walk_minutes": self.total_walk_minutes,
            "total_elapsed_minutes": self.total_elapsed_minutes,
            "cross_zone_transitions": self.cross_zone_transitions,
            "closing_feasible": self.closing_feasible,
            "route_digest": self.route_digest,
        }
