"""Integration tests for the FastAPI REST API."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from chiller_optimizer.api import create_app
from chiller_optimizer.db import InMemoryRepository

REPO_ROOT = Path(__file__).resolve().parents[2]
EVENTS_S2_PATH = REPO_ROOT / "data" / "events_scenario2.json"


class FakeMongoRepository(InMemoryRepository):
    """In-memory repository that reports itself as a connected database."""

    storage_label = "connected"


class TestFastAPI(unittest.TestCase):
    """Covers health, metadata, orders/engineers CRUD, baseline solve, disrupt, and errors."""

    def setUp(self) -> None:
        self.repo = FakeMongoRepository()
        self.client = TestClient(create_app(repository=self.repo))

    def test_health_and_catalog_endpoints(self) -> None:
        h = self.client.get("/api/health")
        self.assertEqual(h.status_code, 200)
        self.assertEqual(h.json()["mongodb"], "connected")
        self.assertEqual(h.json()["supported_event_count"], 30)

        self.assertEqual(len(self.client.get("/api/skills").json()["skills"]), 5)
        self.assertEqual(len(self.client.get("/api/event-types").json()["event_types"]), 30)

    def test_orders_and_engineers_read_and_create(self) -> None:
        orders = self.client.get("/api/orders").json()["orders"]
        self.assertEqual(len(orders), 4)

        add_ord = self.client.post(
            "/api/orders",
            json={
                "order_id": "ORD-777",
                "chiller_type": "75 TR API Test",
                "capacity_tr": 75,
                "priority_weight": 3,
                "due_day": 14,
                "task_durations_days": {
                    "Thermal Sizing": 1,
                    "3D CAD Modeling": 2,
                    "Sheet Metal & Piping": 1,
                    "Electrical & PLC": 1,
                    "2D Manufacturing Drawings": 1,
                },
            },
        )
        self.assertEqual(add_ord.status_code, 201)
        self.assertEqual(len(self.client.get("/api/orders").json()["orders"]), 5)

        add_eng = self.client.post(
            "/api/engineers",
            json={
                "engineer_id": "E9",
                "name": "API Test Engineer",
                "primary_skills": ["Electrical & PLC"],
                "secondary_skills": [],
            },
        )
        self.assertEqual(add_eng.status_code, 201)
        self.assertEqual(len(self.client.get("/api/engineers").json()["engineers"]), 6)

    def test_solve_baseline_and_run_disruption(self) -> None:
        base = self.client.post("/api/solve/baseline", json={})
        self.assertEqual(base.status_code, 200)
        b_json = base.json()
        self.assertEqual(b_json["status"], "OPTIMAL")
        self.assertEqual(b_json["objective_weighted_tardiness_days"], 12.5)
        self.assertEqual(len(b_json["tasks"]), 20)

        preset = json.loads(EVENTS_S2_PATH.read_text(encoding="utf-8"))
        disr = self.client.post(
            "/api/disrupt",
            json={
                **preset,
                "run_mitigation_simulations": False,
            },
        )
        self.assertEqual(disr.status_code, 200)
        d_json = disr.json()
        self.assertEqual(d_json["status"], "OPTIMAL")
        self.assertEqual(d_json["objective_weighted_tardiness_days"], 28.0)
        self.assertEqual(len(d_json["order_summaries"]), 5)
        self.assertEqual(d_json["interrupted_options"], {"restart": 28.0, "resume": 23.0})
        self.assertEqual(len(d_json["tasks"]), 25)
        self.assertEqual(len(d_json["audit_log"]), 2)
        self.assertEqual(len(self.client.get("/api/runs").json()["runs"]), 2)

    def test_invalid_disruption_event_returns_400(self) -> None:
        resp = self.client.post(
            "/api/disrupt",
            json={
                "scenario_id": "bad",
                "cutoff_day": 3,
                "events": [{"event_type": "NOT_A_REAL_EVENT"}],
            },
        )
        self.assertEqual(resp.status_code, 400)

    def test_regression_repeated_reads_never_duplicate_orders_or_engineers(self) -> None:
        for _ in range(3):
            orders = self.client.get("/api/orders").json()["orders"]
            engineers = self.client.get("/api/engineers").json()["engineers"]
            self.assertEqual(len(orders), 4)
            self.assertEqual(len(engineers), 5)

        solve = self.client.post("/api/solve/baseline", json={})
        self.assertEqual(solve.status_code, 200)
        self.assertEqual(solve.json()["status"], "OPTIMAL")

    def test_parse_text_endpoint_returns_validated_batch(self) -> None:
        from unittest.mock import patch

        with patch.dict("os.environ", {"GROQ_API_KEY": "", "GEMINI_API_KEY": ""}):
            resp = self.client.post(
                "/api/disrupt/parse-text",
                json={
                    "text": "Anil is on leave Days 3-5 and cancel ORD-104",
                    "cutoff_day": 3,
                },
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["parser_mode"], "deterministic")
            self.assertEqual(len(body["batch"]["events"]), 2)

            bad = self.client.post(
                "/api/disrupt/parse-text",
                json={"text": "random unrelated sentence", "cutoff_day": 3},
            )
            self.assertEqual(bad.status_code, 400)

    def test_assistant_ask_endpoint_deterministic(self) -> None:
        from unittest.mock import patch

        with patch.dict("os.environ", {"GROQ_API_KEY": "", "GEMINI_API_KEY": ""}):
            resp = self.client.post(
                "/api/assistant/ask",
                json={
                    "question": "Summarize engineer workload",
                    "cutoff_day": 3,
                    "run_simulations": False,
                },
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["tool_name"], "summarize_engineer_workload")
            self.assertEqual(body["assistant_mode"], "deterministic")
            self.assertTrue(body["grounded"])
            self.assertEqual(len(body["tool_data"]["engineers"]), 5)

    def test_auto_preview_approve_active_diff_and_csv_export(self) -> None:
        preview = self.client.get("/api/schedule/auto-preview")
        self.assertEqual(preview.status_code, 200)
        p_json = preview.json()
        self.assertEqual(p_json["schedule_state"], "DRAFT_PREVIEW")
        self.assertEqual(p_json["status"], "OPTIMAL")
        self.assertEqual(p_json["objective_weighted_tardiness_days"], 12.5)
        self.assertFalse(p_json["diff_vs_active"]["has_active"])
        self.assertEqual(
            [r["engineer_id"] for r in p_json["analytics"]["primary_bottleneck"]], ["E1", "E3"]
        )
        self.assertGreater(len(p_json["analytics"]["single_point_of_failure_tasks"]), 0)

        approve = self.client.post(
            "/api/schedule/approve",
            json={
                "scenario_id": p_json["scenario_id"],
                "run_type": "baseline",
                "status": p_json["status"],
                "horizon_days": p_json["horizon_days"],
                "objective_weighted_tardiness_days": p_json["objective_weighted_tardiness_days"],
                "secondary_skill_multiplier": p_json["secondary_skill_multiplier"],
                "tasks": p_json["tasks"],
                "order_summaries": p_json["order_summaries"],
                "engineers": p_json["engineers"],
                "orders": p_json["orders"],
                "approved_by": "Plant Manager",
            },
        )
        self.assertEqual(approve.status_code, 200)
        self.assertEqual(approve.json()["active"]["version"], 1)
        self.assertEqual(approve.json()["active"]["schedule_state"], "ACTIVE")

        active = self.client.get("/api/schedule/active").json()["active"]
        self.assertIsNotNone(active)
        self.assertEqual(active["approved_by"], "Plant Manager")

        # Add a new order and verify auto-preview detects diff vs active v1.
        add_ord = self.client.post(
            "/api/orders",
            json={
                "order_id": "ORD-999",
                "chiller_type": "60 TR Draft Diff Test",
                "capacity_tr": 60,
                "priority_weight": 3,
                "due_day": 10,
                "task_durations_days": {
                    "Thermal Sizing": 1,
                    "3D CAD Modeling": 1,
                    "Sheet Metal & Piping": 1,
                    "Electrical & PLC": 1,
                    "2D Manufacturing Drawings": 1,
                },
            },
        )
        self.assertEqual(add_ord.status_code, 201)
        preview2 = self.client.get("/api/schedule/auto-preview").json()
        self.assertTrue(preview2["diff_vs_active"]["has_active"])
        self.assertEqual(preview2["diff_vs_active"]["active_version"], 1)
        self.assertGreater(preview2["diff_vs_active"]["changed_task_count"], 0)

        csv_resp = self.client.get("/api/export/csv")
        self.assertEqual(csv_resp.status_code, 200)
        lines = [line.strip() for line in csv_resp.text.splitlines() if line.strip()]
        self.assertEqual(
            lines[0],
            "Order_ID,Task_Name,Assigned_Engineer,Start_Day,End_Day,Duration_Days,Is_Secondary_Skill",
        )
        self.assertEqual(len(lines), 21)  # header + 20 tasks from active v1

    def test_edit_and_delete_change_the_plan(self) -> None:
        def score() -> float:
            return self.client.get("/api/schedule/auto-preview").json()[
                "objective_weighted_tardiness_days"
            ]

        self.assertEqual(score(), 12.5)
        order = next(
            o
            for o in self.client.get("/api/orders").json()["orders"]
            if o["order_id"] == "ORD-103"
        )
        edited = self.client.put("/api/orders/ORD-103", json={**order, "due_day": 18})
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(score(), 4.5)

        self.assertEqual(self.client.delete("/api/orders/ORD-104").status_code, 200)
        self.assertEqual(self.client.delete("/api/orders/ORD-104").status_code, 404)
        self.assertEqual(len(self.client.get("/api/orders").json()["orders"]), 3)

        # Without the only electrical engineer no plan exists; the API must say why.
        self.assertEqual(self.client.delete("/api/engineers/E5").status_code, 200)
        preview = self.client.get("/api/schedule/auto-preview").json()
        self.assertFalse(preview["has_solution"])
        self.assertIn("Electrical & PLC", preview["message"])

        self.assertEqual(self.client.post("/api/samples/assignment/load").status_code, 200)
        self.assertEqual(score(), 12.5)

    def test_invalid_edits_are_rejected(self) -> None:
        engineer = self.client.get("/api/engineers").json()["engineers"][0]
        bad_skill = {**engineer, "primary_skills": ["Welding"]}
        self.assertEqual(self.client.put("/api/engineers/E1", json=bad_skill).status_code, 400)
        self.assertEqual(self.client.put("/api/engineers/E99", json=engineer).status_code, 404)
        self.assertEqual(self.client.post("/api/samples/nope/load").status_code, 404)

    def test_last_order_cannot_be_deleted(self) -> None:
        for order_id in ("ORD-101", "ORD-102", "ORD-103"):
            self.assertEqual(self.client.delete(f"/api/orders/{order_id}").status_code, 200)
        self.assertEqual(self.client.delete("/api/orders/ORD-104").status_code, 409)

    def test_larger_sample_can_be_planned(self) -> None:
        self.client.post("/api/samples/larger/load")
        preview = self.client.get("/api/schedule/auto-preview").json()
        self.assertTrue(preview["has_solution"])
        self.assertEqual(len(preview["tasks"]), 40)


if __name__ == "__main__":
    unittest.main()
