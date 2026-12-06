"""Service facade for walkable final-route sequencing."""

from __future__ import annotations

from typing import Any, Sequence

from ..booth_attr_bundler.contracts import BoothProfile, VisitorStrollContext
from ..craft_spacing_opt.contracts import SpacingRankResult
from .contracts import WalkRoutePlan
from .route_planner import WalkRoutePlanner


class WalkRoutePlannerService:
    """Builds a walkable, closing-feasible route from the fine-ranked booth sequence."""

    def __init__(self, policy: dict[str, Any] | None = None) -> None:
        cfg = (policy or {}).get("walk_route", {})
        self.planner = WalkRoutePlanner(
            default_dwell_minutes=float(cfg.get("default_dwell_minutes", 10.0)),
            browse_buffer_minutes=float(cfg.get("browse_buffer_minutes", 10.0)),
            cross_zone_penalty_min=float(cfg.get("cross_zone_penalty_min", 3.0)),
            score_weight=float(cfg.get("score_weight", 0.45)),
            slack_weight=float(cfg.get("slack_weight", 0.35)),
            cross_zone_weight=float(cfg.get("cross_zone_weight", 0.20)),
        )

    def plan_route(
        self,
        booths: Sequence[BoothProfile],
        context: VisitorStrollContext,
        spacing_result: SpacingRankResult,
        dwell_minutes_by_booth: dict[str, float] | None = None,
    ) -> WalkRoutePlan:
        return self.planner.plan(
            booths=booths,
            context=context,
            spacing_result=spacing_result,
            dwell_minutes_by_booth=dwell_minutes_by_booth,
        )
