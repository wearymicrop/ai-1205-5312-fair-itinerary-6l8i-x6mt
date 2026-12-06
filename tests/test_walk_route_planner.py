"""Unit tests for walk_route_planner timing feasibility, slack, and cross-zone arbitration."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from craft_fair_rank.booth_attr_bundler import (
    BoothAttrBundlerService,
    BoothProfile,
    VisitorStrollContext,
)
from craft_fair_rank.closing_window_boost import ClosingWindowBoostService
from craft_fair_rank.core import FairStateStore
from craft_fair_rank.craft_spacing_opt import CraftSpacingOptService
from craft_fair_rank.fair_quota_registry import FairQuotaRegistryService
from craft_fair_rank.stroll_repeat_guard import StrollRepeatGuardService
from craft_fair_rank.visit_score_calib import VisitScoreCalibService
from craft_fair_rank.walk_route_planner import (
    WalkRoutePlannerService,
    WalkTimeMatrix,
)


def _four_zone_booths() -> list[BoothProfile]:
    # Two booths per zone across EAST/SOUTH/WEST/NORTH with varied closing windows.
    return [
        BoothProfile("E1", "东摊一", "ceramic", "EAST", 4.0, 90.0, "national", True, False, (3.0, 0.3, -0.7), (0.9, 0.8, 0.7)),
        BoothProfile("E2", "东摊二", "ceramic", "EAST", 5.0, 95.0, "provincial", True, False, (2.8, 0.3, -0.6), (0.85, 0.8, 0.7)),
        BoothProfile("S1", "南摊急", "lacquer", "SOUTH", 6.0, 24.0, "national", True, False, (2.6, 0.4, -0.6), (0.84, 0.79, 0.75)),
        BoothProfile("S2", "南摊宽", "lacquer", "SOUTH", 7.0, 120.0, "municipal", True, False, (2.0, 0.2, -0.4), (0.7, 0.65, 0.6)),
        BoothProfile("W1", "西摊一", "tie_dye", "WEST", 8.0, 70.0, "provincial", False, False, (2.2, 0.4, -0.5), (0.76, 0.72, 0.68)),
        BoothProfile("W2", "西摊二", "bamboo_weave", "WEST", 9.0, 110.0, "municipal", False, False, (1.8, 0.2, -0.4), (0.7, 0.65, 0.61)),
        BoothProfile("N1", "北摊急", "paper_cut", "NORTH", 3.0, 20.0, "national", True, False, (2.4, 0.3, -0.5), (0.73, 0.69, 0.64)),
        BoothProfile("N2", "北摊远", "woodblock", "NORTH", 12.0, 14.0, "provincial", True, False, (2.7, 0.6, -0.8), (0.9, 0.84, 0.77)),
    ]


class TestWalkTimeMatrix(unittest.TestCase):
    def test_origin_walk_uses_booth_walk_minutes(self) -> None:
        booths = _four_zone_booths()
        matrix = WalkTimeMatrix(booths, origin_zone="EAST", cross_zone_penalty_min=3.0)
        self.assertEqual(matrix.origin_walk_minutes("E1"), 4.0)
        self.assertEqual(matrix.origin_walk_minutes("N2"), 12.0)

    def test_cross_zone_adds_penalty_and_intra_zone_does_not(self) -> None:
        booths = _four_zone_booths()
        matrix = WalkTimeMatrix(booths, origin_zone="EAST", cross_zone_penalty_min=3.0)
        intra = matrix.walk_minutes_between("E1", "E2")
        cross = matrix.walk_minutes_between("E1", "S1")
        # Same-zone: 0.55 * (4 + 5) = 4.95, no penalty.
        self.assertAlmostEqual(intra, 4.95, places=6)
        # Cross-zone: 0.55 * (4 + 6) + 3.0 = 8.5.
        self.assertAlmostEqual(cross, 8.5, places=6)
        self.assertFalse(matrix.is_cross_zone("E1", "E2"))
        self.assertTrue(matrix.is_cross_zone("E1", "S1"))
        self.assertTrue(matrix.is_cross_zone(None, "S1"))
        self.assertFalse(matrix.is_cross_zone(None, "E1"))

    def test_same_booth_walk_is_zero(self) -> None:
        booths = _four_zone_booths()
        matrix = WalkTimeMatrix(booths, origin_zone="EAST", cross_zone_penalty_min=3.0)
        self.assertEqual(matrix.walk_minutes_between("E1", "E1"), 0.0)

    def test_padding_slots_are_ignored(self) -> None:
        booths = _four_zone_booths() + [BoothProfile.padding_slot(1)]
        matrix = WalkTimeMatrix(booths, origin_zone="EAST", cross_zone_penalty_min=3.0)
        self.assertNotIn("PAD-1", matrix._zone_by_id)


class TestWalkRoutePlanner(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = FairStateStore(Path(self.tmpdir.name) / "walk.db")
        self.bundler = BoothAttrBundlerService()
        self.calib = VisitScoreCalibService()
        self.quota = FairQuotaRegistryService(self.store)
        self.quota.register_from_dict(
            {
                "edition_id": "Q-WALK-1",
                "fair_date": "2026-12-12",
                "status": "ACTIVE",
                "total_slots": 8,
                "sliding_window": 3,
                "max_per_craft_in_window": 1,
                "category_weights": {
                    "ceramic": 0.2,
                    "lacquer": 0.2,
                    "tie_dye": 0.15,
                    "paper_cut": 0.15,
                    "bamboo_weave": 0.15,
                    "woodblock": 0.15,
                },
            }
        )
        self.closing = ClosingWindowBoostService(self.store, self.quota)
        self.guard = StrollRepeatGuardService(self.store)
        self.spacing = CraftSpacingOptService(self.quota)
        self.walk = WalkRoutePlannerService()
        self.ctx = VisitorStrollContext("VIS-WALK", "EAST", raining=False, top_k=8)

    def tearDown(self) -> None:
        self.store.close()
        self.tmpdir.cleanup()

    def _spacing(self, booths: list[BoothProfile]):
        bundled = self.bundler.bundle_batch(booths, self.ctx)
        cal = self.calib.calibrate_batch(bundled)
        cls_rep = self.closing.evaluate_closing_windows(booths, self.ctx, fair_date="2026-12-12")
        fat = self.guard.evaluate_fatigue("VIS-WALK", booths, history=[], persist_history=False)
        return self.spacing.rerank(bundled, cal, cls_rep, fat, fair_date="2026-12-12", top_k=8)

    def test_every_stop_arrives_no_later_than_closing_with_buffer(self) -> None:
        booths = _four_zone_booths()
        spacing_res = self._spacing(booths)
        plan = self.walk.plan_route(booths, self.ctx, spacing_res)
        self.assertTrue(plan.closing_feasible)
        for stop in plan.stops:
            self.assertGreaterEqual(stop.arrival_slack_min, plan.browse_buffer_minutes)
            self.assertLessEqual(
                stop.arrival_minute,
                stop.closing_in_minutes - plan.browse_buffer_minutes + 1e-9,
            )

    def test_cumulative_walk_and_elapsed_ledger_consistency(self) -> None:
        booths = _four_zone_booths()
        spacing_res = self._spacing(booths)
        plan = self.walk.plan_route(booths, self.ctx, spacing_res)
        cum_walk = 0.0
        elapsed = 0.0
        for stop in plan.stops:
            cum_walk += stop.walk_from_previous_min
            elapsed += stop.walk_from_previous_min + stop.dwell_minutes
            self.assertAlmostEqual(stop.cumulative_walk_min, round(cum_walk, 6), places=6)
            self.assertAlmostEqual(stop.arrival_minute, round(elapsed - stop.dwell_minutes, 6), places=6)
        self.assertAlmostEqual(plan.total_walk_minutes, round(cum_walk, 6), places=6)
        self.assertAlmostEqual(
            plan.total_elapsed_minutes,
            round(plan.total_walk_minutes + sum(s.dwell_minutes for s in plan.stops), 6),
            places=6,
        )

    def test_booth_feasible_at_origin_but_unreachable_after_accumulated_time_is_deferred(self) -> None:
        # S1 is individually reachable from the origin (walk 6 -> slack 24-6 = 18 >=
        # buffer 10), so it passes the upstream closing check. After earlier stops add
        # walk + dwell, its arrival would miss the window, and the walk planner must
        # defer it rather than emit a late-arriving stop.
        booths = _four_zone_booths()
        spacing_res = self._spacing(booths)

        # The booth must first survive the upstream single-booth reachability filter...
        ranked_ids = {item.booth_id for item in spacing_res.ranked_items}
        self.assertIn("S1", ranked_ids)

        plan = self.walk.plan_route(booths, self.ctx, spacing_res)
        deferred_map = {d.booth_id: d.reason_code for d in plan.deferred}
        self.assertIn("S1", deferred_map)
        self.assertEqual(deferred_map["S1"], "UNREACHABLE_BEFORE_CLOSING")
        self.assertNotIn("S1", {s.booth_id for s in plan.stops})

    def test_upstream_blocked_booth_never_reaches_walk_planner(self) -> None:
        # N2 (walk 12, closes 14) violates closing < walk + buffer at the single-booth
        # stage, so the closing-window boost blocks it before route sequencing.
        booths = _four_zone_booths()
        spacing_res = self._spacing(booths)
        spacing_deferred = {d.booth_id: d.reason_code for d in spacing_res.deferred_items}
        self.assertEqual(spacing_deferred.get("N2"), "UNREACHABLE_BEFORE_CLOSING")
        plan = self.walk.plan_route(booths, self.ctx, spacing_res)
        self.assertNotIn("N2", {s.booth_id for s in plan.stops})
        self.assertNotIn("N2", {d.booth_id for d in plan.deferred})

    def test_deterministic_identical_inputs_yield_identical_route_and_digest(self) -> None:
        booths = _four_zone_booths()
        spacing_res = self._spacing(booths)
        plan_a = self.walk.plan_route(booths, self.ctx, spacing_res)
        plan_b = self.walk.plan_route(booths, self.ctx, spacing_res)
        self.assertEqual([s.booth_id for s in plan_a.stops], [s.booth_id for s in plan_b.stops])
        self.assertEqual(
            [s.arrival_minute for s in plan_a.stops],
            [s.arrival_minute for s in plan_b.stops],
        )
        self.assertEqual(plan_a.route_digest, plan_b.route_digest)
        self.assertEqual(plan_a.to_dict(), plan_b.to_dict())

    def test_input_order_shuffle_does_not_change_route(self) -> None:
        booths = _four_zone_booths()
        spacing_res = self._spacing(booths)
        plan_base = self.walk.plan_route(booths, self.ctx, spacing_res)

        shuffled = [booths[3], booths[0], booths[7], booths[2], booths[5], booths[1], booths[6], booths[4]]
        spacing_shuf = self._spacing(shuffled)
        plan_shuf = self.walk.plan_route(shuffled, self.ctx, spacing_shuf)
        self.assertEqual(
            [s.booth_id for s in plan_base.stops],
            [s.booth_id for s in plan_shuf.stops],
        )

    def test_cross_zone_penalty_reduces_zone_ping_pong(self) -> None:
        booths = _four_zone_booths()
        spacing_res = self._spacing(booths)
        high_cost = WalkRoutePlannerService(
            {"walk_route": {"cross_zone_penalty_min": 3.0, "cross_zone_weight": 0.9, "browse_buffer_minutes": 2.0}}
        )
        plan = high_cost.plan_route(booths, self.ctx, spacing_res)
        # With a strong anti-ping-pong weight, consecutive same-zone booths should be
        # clustered where the closing window allows.
        zones = [s.zone_code for s in plan.stops]
        adjacent_same_zone = sum(1 for i in range(1, len(zones)) if zones[i] == zones[i - 1])
        self.assertGreaterEqual(adjacent_same_zone, 1)

    def test_urgent_far_booth_prioritized_over_comfortable_near_booth(self) -> None:
        # Build a tight case: a near booth with a wide closing window and a farther
        # booth about to close. The urgent far booth must be scheduled first while
        # still feasible.
        booths = [
            BoothProfile("NEAR-OK", "近宽摊", "ceramic", "EAST", 2.0, 120.0, "municipal", True, False, (2.9, 0.3, -0.6), (0.9, 0.8, 0.7)),
            BoothProfile("FAR-URG", "远急摊", "lacquer", "SOUTH", 5.0, 20.0, "national", True, False, (2.5, 0.4, -0.6), (0.84, 0.79, 0.75)),
        ]
        ctx = VisitorStrollContext("VIS-URG", "EAST", top_k=2)
        bundled = self.bundler.bundle_batch(booths, ctx)
        cal = self.calib.calibrate_batch(bundled)
        cls_rep = self.closing.evaluate_closing_windows(booths, ctx, fair_date="2026-12-12")
        fat = self.guard.evaluate_fatigue("VIS-URG", booths, history=[], persist_history=False)
        spacing_res = self.spacing.rerank(bundled, cal, cls_rep, fat, fair_date="2026-12-12", top_k=2)

        plan = WalkRoutePlannerService(
            {"walk_route": {"browse_buffer_minutes": 4.0, "cross_zone_weight": 0.0}}
        ).plan_route(booths, ctx, spacing_res)
        self.assertEqual(plan.stops[0].booth_id, "FAR-URG")
        self.assertTrue(plan.stops[0].arrival_slack_min >= 4.0)

    def test_custom_dwell_overrides_default_and_can_make_booth_infeasible(self) -> None:
        booths = _four_zone_booths()
        spacing_res = self._spacing(booths)
        # A large uniform dwell pushes later arrivals past their closing windows.
        plan_long = self.walk.plan_route(
            booths, self.ctx, spacing_res, dwell_minutes_by_booth={b.booth_id: 30.0 for b in booths}
        )
        plan_short = self.walk.plan_route(
            booths, self.ctx, spacing_res, dwell_minutes_by_booth={b.booth_id: 2.0 for b in booths}
        )
        self.assertLessEqual(len(plan_long.stops), len(plan_short.stops))
        self.assertTrue(all(s.dwell_minutes == 30.0 for s in plan_long.stops))

    def test_empty_ranking_returns_empty_feasible_plan(self) -> None:
        booths = _four_zone_booths()
        spacing_res = self._spacing(booths)
        empty = type(spacing_res)(
            edition_id=spacing_res.edition_id,
            edition_digest=spacing_res.edition_digest,
            sliding_window=spacing_res.sliding_window,
            max_per_craft_in_window=spacing_res.max_per_craft_in_window,
            quota_caps=dict(spacing_res.quota_caps),
            ranked_items=(),
            deferred_items=(),
            window_invariant_ok=True,
            quota_invariant_ok=True,
        )
        plan = self.walk.plan_route(booths, self.ctx, empty)
        self.assertEqual(plan.stops, ())
        self.assertEqual(plan.deferred, ())
        self.assertEqual(plan.total_walk_minutes, 0.0)
        self.assertTrue(plan.closing_feasible)

    def test_cross_zone_transition_count_matches_stop_flags(self) -> None:
        booths = _four_zone_booths()
        spacing_res = self._spacing(booths)
        plan = self.walk.plan_route(booths, self.ctx, spacing_res)
        self.assertEqual(plan.cross_zone_transitions, sum(1 for s in plan.stops if s.cross_zone))
        # First stop flag reflects the visitor's origin zone.
        if plan.stops:
            origin_match = plan.stops[0].zone_code == self.ctx.current_zone
            self.assertEqual(plan.stops[0].cross_zone, not origin_match)


if __name__ == "__main__":
    unittest.main()
