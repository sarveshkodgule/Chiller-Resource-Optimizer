"""Integration tests for the FastAPI REST API."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from chiller_optimizer.api import create_app
from chiller_optimizer.models import Engineer, Order

REPO_ROOT = Path(__file__).resolve().parents[2]
EVENTS_S2_PATH = REPO_ROOT / "data" / "events_scenario2.json"


class FakeMongoRepository:
    """Deterministic in-memory repository mirroring MongoRepository."""

    def __init__(self) -> None:
        self.db_name = "test_chiller_optimizer"
        self.orders: list[Order] = []
        self.engineers: list[Engineer] = []
        self.runs: list[dict[str, Any]] = []
        self.audit_logs: list[dict[str, Any]] = []

    def ping(self) -> bool:
        return True

    def seed_if_empty(self, orders_ds, engineers_ds) -> bool:
        if not self.orders:
            self.orders = list(orders_ds.orders)
        if not self.engineers:
            self.engineers = list(engineers_ds.engineers)
        return True

    def load_orders(self):
        return list(self.orders) if self.orders else None

    def upsert_order(self, order: Order) -> bool:
        self.orders = [o for o in self.orders if o.order_id != order.order_id] + [order]
        return True

    def load_engineers(self):
        return list(self.engineers) if self.engineers else None

    def upsert_engineer(self, engineer: Engineer) -> bool:
        self.engineers = [e for e in self.engineers if e.engineer_id != engineer.engineer_id] + [engineer]
        return True

    def save_run(self, payload: dict[str, Any]) -> bool:
        self.runs.insert(0, payload)
        return True

    def list_runs(self, limit: int = 25):
        return self.runs[:limit]

    def save_audit_entries(self, scenario_id: str, entries: list[dict[str, Any]]) -> bool:
        self.audit_logs = entries + self.audit_logs
        return True

    def list_audit_logs(self, limit: int = 100):
        return self.audit_logs[:limit]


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
        self.assertEqual(d_json["objective_weighted_tardiness_days"], 30.0)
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


if __name__ == "__main__":
    unittest.main()
