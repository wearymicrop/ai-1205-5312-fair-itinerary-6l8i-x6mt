"""Deterministic walkable-route planner sequencing ranked booths under closing windows.

The fine-ranking stage only orders booths by per-booth score; this planner turns that
ordering into a route the visitor can physically complete. At every step it accumulates
the prior walking and dwell time and rejects any booth whose arrival would be later than
its closing time (with a browse buffer). The next stop is chosen by trading off booth
score, remaining arrival slack (urgent far booths first), and the cross-zone transition
cost, so that the route does not ping-pong across the four zones.
"""

from __future__ import annotations

import hashlib
import json
from typing import Sequence

from ..booth_attr_bundler.contracts import BoothProfile, VisitorStrollContext
from ..craft_spacing_opt.contracts import SpacingRankResult
from .contracts import WalkRouteDeferred, WalkRoutePlan, WalkRouteStop
from .walk_matrix import WalkTimeMatrix


class WalkRoutePlanner:
    """Greedy insertion planner with deterministic, fully-tie-broken stop arbitration."""

    def __init__(
        self,
        default_dwell_minutes: float = 10.0,
        browse_buffer_minutes: float = 10.0,
        cross_zone_penalty_min: float = 3.0,
        score_weight: float = 0.45,
        slack_weight: float = 0.35,
        cross_zone_weight: float = 0.20,
    ) -> None:
        self.default_dwell_minutes = float(max(0.0, default_dwell_minutes))
        self.browse_buffer_minutes = float(max(0.0, browse_buffer_minutes))
        self.cross_zone_penalty_min = float(max(0.0, cross_zone_penalty_min))
        self.score_weight = float(score_weight)
        self.slack_weight = float(slack_weight)
        self.cross_zone_weight = float(cross_zone_weight)

    def plan(
        self,
        booths: Sequence[BoothProfile],
        context: VisitorStrollContext,
        spacing_result: SpacingRankResult,
        dwell_minutes_by_booth: dict[str, float] | None = None,
    ) -> WalkRoutePlan:
        booths_by_id = {b.booth_id: b for b in booths if not b.is_padding}
        ranked = list(spacing_result.ranked_items)
        edition_id = spacing_result.edition_id
        origin_zone = context.current_zone

        matrix = WalkTimeMatrix(
            booths=booths,
            origin_zone=origin_zone,
            cross_zone_penalty_min=self.cross_zone_penalty_min,
        )
        dwell_map = {str(k): float(v) for k, v in (dwell_minutes_by_booth or {}).items()}

        # Rank-normalize booth composite scores and the closing countdowns so the three
        # arbitration signals share a scale-invariant [0, 1] range (mirrors the reranker).
        raw_value = {item.booth_id: float(item.composite_score) for item in ranked}
        raw_remaining = {
            item.booth_id: float(booths_by_id[item.booth_id].closing_in_minutes)
            for item in ranked
            if item.booth_id in booths_by_id
        }
        norm_value = _rank_normalize(raw_value)
        norm_remaining = _rank_normalize(raw_remaining)

        remaining_ids = [item.booth_id for item in ranked if item.booth_id in booths_by_id]
        rank_by_id = {item.booth_id: item.final_rank for item in ranked}
        value_by_id = {item.booth_id: item.composite_score for item in ranked}

        stops: list[WalkRouteStop] = []
        deferred: list[WalkRouteDeferred] = []

        # Elapsed minute = cumulative walking + cumulative dwell consumed so far.
        elapsed_min = 0.0
        cumulative_walk = 0.0
        previous_id: str | None = None

        while remaining_ids:
            candidates: list[tuple[float, str]] = []
            infeasible: list[tuple[str, str]] = []

            for booth_id in remaining_ids:
                booth = booths_by_id[booth_id]
                dwell = dwell_map.get(booth_id, self.default_dwell_minutes)
                walk = matrix.walk_minutes_between(previous_id, booth_id)
                arrival = elapsed_min + walk
                slack = float(booth.closing_in_minutes) - arrival
                # Arrival must leave the required browse buffer before the booth closes.
                if slack < self.browse_buffer_minutes:
                    infeasible.append(
                        (
                            booth_id,
                            "UNREACHABLE_BEFORE_CLOSING",
                        )
                    )
                    continue

                cross_zone = matrix.is_cross_zone(previous_id, booth_id)
                score_term = norm_value.get(booth_id, 0.0)
                # Lower remaining time -> higher urgency -> higher term.
                urgency_term = 1.0 - norm_remaining.get(booth_id, 0.0)
                # Arrival slack normalized against the booth's own closing horizon keeps
                # far-about-to-close booths ahead of near booths with ample slack.
                horizon = max(float(booth.closing_in_minutes), 1e-9)
                slack_term = max(0.0, min(1.0, slack / horizon))
                cross_term = 1.0 if cross_zone else 0.0

                insertion_score = (
                    self.score_weight * score_term
                    + self.slack_weight * (0.5 * urgency_term + 0.5 * slack_term)
                    - self.cross_zone_weight * cross_term
                )
                candidates.append((round(insertion_score, 8), booth_id))

            if not candidates:
                for booth_id, reason in infeasible:
                    booth = booths_by_id[booth_id]
                    deferred.append(
                        WalkRouteDeferred(
                            booth_id=booth_id,
                            craft_category=booth.craft_category,
                            zone_code=booth.zone_code,
                            final_rank=rank_by_id.get(booth_id, 0),
                            reason_code=reason,
                            detail=(
                                f"arrival_slack below buffer {self.browse_buffer_minutes:.2f}min"
                            ),
                        )
                    )
                break

            # Deterministic arbitration: highest insertion score, then fine-rank order,
            # then booth id, so identical inputs always yield identical routes.
            candidates.sort(key=lambda tup: (-tup[0], rank_by_id.get(tup[1], 1 << 30), tup[1]))
            _, chosen_id = candidates[0]
            chosen = booths_by_id[chosen_id]
            dwell = dwell_map.get(chosen_id, self.default_dwell_minutes)
            walk = matrix.walk_minutes_between(previous_id, chosen_id)
            arrival = elapsed_min + walk
            slack = float(chosen.closing_in_minutes) - arrival
            cross_zone = matrix.is_cross_zone(previous_id, chosen_id)

            cumulative_walk = round(cumulative_walk + walk, 6)
            elapsed_min = round(elapsed_min + walk + dwell, 6)

            chosen_score = next(s for s, bid in candidates if bid == chosen_id)
            stops.append(
                WalkRouteStop(
                    stop_index=len(stops) + 1,
                    booth_id=chosen_id,
                    craft_category=chosen.craft_category,
                    zone_code=chosen.zone_code,
                    final_rank=rank_by_id.get(chosen_id, 0),
                    booth_value=round(float(value_by_id.get(chosen_id, 0.0)), 8),
                    walk_from_previous_min=round(walk, 6),
                    dwell_minutes=round(dwell, 6),
                    cumulative_walk_min=cumulative_walk,
                    arrival_minute=round(arrival, 6),
                    closing_in_minutes=round(float(chosen.closing_in_minutes), 6),
                    arrival_slack_min=round(slack, 6),
                    cross_zone=cross_zone,
                    insertion_score=round(chosen_score, 8),
                )
            )

            previous_id = chosen_id
            remaining_ids.remove(chosen_id)
            # Any booth already known infeasible at this clock stays deferred; re-check
            # the rest on the next iteration since elapsed time only grows.
            for booth_id, reason in infeasible:
                if booth_id in remaining_ids:
                    booth = booths_by_id[booth_id]
                    deferred.append(
                        WalkRouteDeferred(
                            booth_id=booth_id,
                            craft_category=booth.craft_category,
                            zone_code=booth.zone_code,
                            final_rank=rank_by_id.get(booth_id, 0),
                            reason_code=reason,
                            detail=f"arrival_slack below buffer {self.browse_buffer_minutes:.2f}min",
                        )
                    )
                    remaining_ids.remove(booth_id)

        # Any ranked booth never scheduled (e.g. pool exhausted after a hard break) is
        # recorded explicitly rather than silently dropped.
        scheduled = {s.booth_id for s in stops}
        deferred_ids = {d.booth_id for d in deferred}
        for booth_id in remaining_ids:
            if booth_id in scheduled or booth_id in deferred_ids:
                continue
            booth = booths_by_id[booth_id]
            deferred.append(
                WalkRouteDeferred(
                    booth_id=booth_id,
                    craft_category=booth.craft_category,
                    zone_code=booth.zone_code,
                    final_rank=rank_by_id.get(booth_id, 0),
                    reason_code="WALK_ROUTE_DEFERRED",
                    detail="not embedded before planner termination",
                )
            )

        cross_zone_transitions = sum(1 for s in stops if s.cross_zone)
        total_walk = round(sum(s.walk_from_previous_min for s in stops), 6)
        total_elapsed = round(
            total_walk + sum(s.dwell_minutes for s in stops), 6
        )
        closing_feasible = all(
            s.arrival_slack_min >= self.browse_buffer_minutes for s in stops
        )
        route_digest = _route_digest(
            visitor_id=context.visitor_id,
            edition_id=edition_id,
            origin_zone=origin_zone,
            stops=stops,
            params={
                "dwell": self.default_dwell_minutes,
                "buffer": self.browse_buffer_minutes,
                "cross_penalty": self.cross_zone_penalty_min,
            },
        )

        return WalkRoutePlan(
            visitor_id=context.visitor_id,
            edition_id=edition_id,
            origin_zone=origin_zone,
            default_dwell_minutes=self.default_dwell_minutes,
            browse_buffer_minutes=self.browse_buffer_minutes,
            cross_zone_penalty_min=self.cross_zone_penalty_min,
            stops=tuple(stops),
            deferred=tuple(deferred),
            total_walk_minutes=total_walk,
            total_elapsed_minutes=total_elapsed,
            cross_zone_transitions=cross_zone_transitions,
            closing_feasible=closing_feasible,
            route_digest=route_digest,
        )


def _rank_normalize(raw: dict[str, float]) -> dict[str, float]:
    """Map values to scale-invariant [0, 1] rank scores with stable tie handling."""
    if not raw:
        return {}
    n = len(raw)
    if n == 1:
        return {next(iter(raw)): 1.0}
    ordered = sorted(raw.items(), key=lambda kv: (kv[1], kv[0]))
    out: dict[str, float] = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and abs(ordered[j + 1][1] - ordered[i][1]) <= 1e-12:
            j += 1
        val = (0.5 * (i + j)) / (n - 1)
        for idx in range(i, j + 1):
            out[ordered[idx][0]] = round(val, 8)
        i = j + 1
    return out


def _route_digest(
    visitor_id: str,
    edition_id: str,
    origin_zone: str,
    stops: Sequence[WalkRouteStop],
    params: dict[str, float],
) -> str:
    seed = {
        "visitor_id": visitor_id,
        "edition_id": edition_id,
        "origin_zone": origin_zone,
        "params": params,
        "stops": [
            {
                "booth_id": s.booth_id,
                "arrival": s.arrival_minute,
                "slack": s.arrival_slack_min,
                "walk": s.walk_from_previous_min,
            }
            for s in stops
        ],
    }
    encoded = json.dumps(seed, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "WALK-" + hashlib.sha256(encoded).hexdigest()[:12].upper()
