"""End-to-end integration tests for craft_fair_rank WAL propagation, CLI, and HTTP API."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from craft_fair_rank.cli import run_degraded, run_demo, run_quota_alloc, run_rank_command, run_walk_route_command
from craft_fair_rank.server import create_http_server


def _default_booths() -> list[dict]:
    sample = Path(__file__).resolve().parents[1] / "sample_data" / "craft_fair_booths.json"
    return json.loads(sample.read_text(encoding="utf-8"))["booths"]


class TestCraftFairRankEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmpdir.name) / "fair_e2e.db")
        self.server = create_http_server(host="127.0.0.1", port=0, db_path=self.db_path)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.service.close()
        self.server.server_close()
        self.thread.join(timeout=3.0)
        self.tmpdir.cleanup()

    def _call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(url, data=raw, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_healthz_and_routes_manifest(self) -> None:
        st_h, health = self._call("GET", "/healthz")
        self.assertEqual(st_h, 200)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["store"]["journal_mode"], "wal")

        st_r, routes = self._call("GET", "/routes")
        self.assertEqual(st_r, 200)
        paths = {r["path"] for r in routes["routes"]}
        self.assertIn("/api/rank", paths)
        self.assertIn("/api/quotas/promote", paths)

    def test_http_wal_propagation_quota_promote_and_rank(self) -> None:
        """WAL propagation: fair_quota_registry -> closing_window_boost & craft_spacing_opt -> market_rank_journal."""
        st_bad, bad = self._call(
            "POST",
            "/api/quotas/promote",
            {"edition_id": "FAIR-QUOTA-EVE-V2", "target_status": "ACTIVE", "expected_version": 99},
        )
        self.assertEqual(st_bad, 409)
        self.assertEqual(bad["error"], "STALE_QUOTA_VERSION")

        st_ok, ok = self._call(
            "POST",
            "/api/quotas/promote",
            {"edition_id": "FAIR-QUOTA-EVE-V2", "target_status": "ACTIVE", "expected_version": 1},
        )
        self.assertEqual(st_ok, 200)
        self.assertEqual(ok["edition"]["status"], "ACTIVE")

        st_rank, rank_res = self._call("POST", "/api/rank", {"pad_to_batch": 14})
        self.assertEqual(st_rank, 200)
        self.assertEqual(rank_res["edition_id"], "FAIR-QUOTA-EVE-V2")
        self.assertTrue(rank_res["quota_conserved"])
        self.assertTrue(rank_res["window_valid"])
        self.assertTrue(rank_res["batch_invariant"])

        st_j, journal = self._call("GET", "/api/journal/entries")
        self.assertEqual(st_j, 200)
        self.assertGreaterEqual(len(journal["entries"]), 1)

    def test_walk_route_timing_ledger_persisted_to_journal(self) -> None:
        st_rank, rank_res = self._call("POST", "/api/rank", {})
        self.assertEqual(st_rank, 200)
        st_j, journal = self._call("GET", "/api/journal/entries")
        self.assertEqual(st_j, 200)
        latest = journal["entries"][0]
        self.assertIsNotNone(latest["walk_route"])
        # The persisted ledger retains total walk time and per-stop arrival slack.
        self.assertEqual(
            latest["walk_route"]["total_walk_minutes"],
            rank_res["walk_route"]["total_walk_minutes"],
        )
        self.assertEqual(
            latest["walk_route"]["route_digest"],
            rank_res["walk_route"]["route_digest"],
        )
        persisted_stops = latest["walk_route"]["stops"]
        for stop in persisted_stops:
            self.assertIn("arrival_slack_min", stop)
            self.assertIn("cumulative_walk_min", stop)

    def test_http_calib_score_and_quota_register_hamilton_conservation(self) -> None:
        st_reg, reg = self._call(
            "POST",
            "/api/quotas/register",
            {
                "edition_id": "FAIR-CUSTOM-V1",
                "fair_date": "2026-12-13",
                "status": "STAGED",
                "total_slots": 9,
                "sliding_window": 3,
                "max_per_craft_in_window": 1,
                "category_weights": {"ceramic": 0.41, "lacquer": 0.33, "tie_dye": 0.26},
            },
        )
        self.assertEqual(st_reg, 200)
        self.assertEqual(sum(reg["edition"]["allocated_slots"].values()), 9)

        st_cal, cal = self._call("POST", "/api/calib/score", {"pad_to_batch": 12})
        self.assertEqual(st_cal, 200)
        self.assertEqual(len(cal["scores"]), 12)

    def test_http_list_quotas_endpoint(self) -> None:
        st, body = self._call("GET", "/api/quotas/editions")
        self.assertEqual(st, 200)
        ids = {e["edition_id"] for e in body["editions"]}
        self.assertIn("FAIR-QUOTA-DAY-V1", ids)

    def test_http_rank_includes_walkable_route_with_timing_ledger(self) -> None:
        st, body = self._call("POST", "/api/rank", {"pad_to_batch": 14})
        self.assertEqual(st, 200)
        route = body["walk_route"]
        self.assertIn("route_digest", route)
        self.assertTrue(route["closing_feasible"])
        # Every stop records cumulative walk and arrival slack, arriving before closing.
        for stop in route["stops"]:
            self.assertGreaterEqual(stop["arrival_slack_min"], route["browse_buffer_minutes"])
            self.assertLessEqual(
                stop["arrival_minute"],
                stop["closing_in_minutes"] - route["browse_buffer_minutes"] + 1e-9,
            )
            self.assertIn("walk_from_previous_min", stop)
        self.assertGreater(route["total_walk_minutes"], 0.0)
        self.assertEqual(
            route["total_walk_minutes"],
            round(sum(s["walk_from_previous_min"] for s in route["stops"]), 6),
        )

    def test_http_walk_route_endpoint_returns_standalone_plan(self) -> None:
        st, body = self._call("POST", "/api/walk-route", {"dwell_minutes_by_booth": {}})
        self.assertEqual(st, 200)
        self.assertIn("stops", body)
        self.assertIn("deferred", body)
        self.assertEqual(body["visitor_id"], "VIS-2026-881")
        # Deterministic: a second identical call yields the same digest.
        st2, body2 = self._call("POST", "/api/walk-route", {})
        self.assertEqual(st2, 200)
        self.assertEqual(body["route_digest"], body2["route_digest"])

    def test_http_walk_route_dwell_override_shrinks_feasible_coverage(self) -> None:
        st_base, base = self._call("POST", "/api/walk-route", {})
        st_long, long_dwell = self._call(
            "POST",
            "/api/walk-route",
            {"dwell_minutes_by_booth": {b["booth_id"]: 40.0 for b in _default_booths()}},
        )
        self.assertEqual(st_base, 200)
        self.assertEqual(st_long, 200)
        self.assertLessEqual(len(long_dwell["stops"]), len(base["stops"]))
        self.assertTrue(all(s["dwell_minutes"] == 40.0 for s in long_dwell["stops"]))

    def test_walk_route_listed_in_routes_manifest(self) -> None:
        st, routes = self._call("GET", "/routes")
        self.assertEqual(st, 200)
        self.assertIn("/api/walk-route", {r["path"] for r in routes["routes"]})

    def test_cli_demo_and_degraded_modes(self) -> None:
        demo = run_demo(db_path=str(Path(self.tmpdir.name) / "cli_demo.db"))
        self.assertTrue(demo["padded_batch_order_match"])
        self.assertTrue(demo["itinerary"]["quota_conserved"])

        deg = run_degraded(db_path=str(Path(self.tmpdir.name) / "cli_deg.db"))
        self.assertIn("STALE_QUOTA_VERSION", deg["stale_cas_error"])
        self.assertAlmostEqual(deg["extreme_softmax_sum"], 1.0, places=8)
        self.assertTrue(deg["hamilton_allocation"]["conserved"])
        self.assertIn("BTH-OOD-999", deg["ood_rejected_ids"])
        self.assertEqual(deg["empty_relevant_metrics"]["status_code"], "EMPTY_RELEVANT_SET")

    def test_cli_domain_subcommands_rank_and_quota_alloc(self) -> None:
        ranked = run_rank_command(top_k=5, raining=True, pad_to=12)
        self.assertTrue(ranked["window_valid"])
        self.assertTrue(ranked["batch_invariant"])

        alloc = run_quota_alloc(total_slots=11)
        self.assertTrue(alloc["conserved"])
        self.assertEqual(sum(alloc["allocated_slots"].values()), 11)

    def test_cli_walk_route_command_emits_deterministic_ledger(self) -> None:
        first = run_walk_route_command(top_k=6, dwell=None, pad_to=None)
        second = run_walk_route_command(top_k=6, dwell=None, pad_to=None)
        self.assertEqual(
            [s["booth_id"] for s in first["walk_route"]["stops"]],
            [s["booth_id"] for s in second["walk_route"]["stops"]],
        )
        self.assertEqual(first["walk_route"]["route_digest"], second["walk_route"]["route_digest"])
        self.assertTrue(first["walk_route"]["closing_feasible"])
        for stop in first["walk_route"]["stops"]:
            self.assertGreaterEqual(
                stop["arrival_slack_min"], first["walk_route"]["browse_buffer_minutes"]
            )


if __name__ == "__main__":
    unittest.main()
