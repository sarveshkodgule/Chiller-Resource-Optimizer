"""Regression tests for disruptions: overlapping leave, started work, and repeated replans."""

from __future__ import annotations

import base64
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from chiller_optimizer.api import create_app
from chiller_optimizer.db import InMemoryRepository
from chiller_optimizer.models import CANONICAL_SKILLS

THERMAL, CAD, PIPING, ELECTRICAL, DRAWINGS = CANONICAL_SKILLS


def leave(engineer_id: str, start: int, end: int) -> dict:
    return {
        "event_type": "ENGINEER_LEAVE",
        "engineer_id": engineer_id,
        "start_day": start,
        "end_day": end,
    }


def task_event(event_type: str, order_id: str, task_name: str, **fields) -> dict:
    return {"event_type": event_type, "order_id": order_id, "task_name": task_name, **fields}


class ApiCase(unittest.TestCase):
    def setUp(self) -> None:
        no_keys = patch.dict(
            "os.environ", {"GROQ_API_KEY": "", "GEMINI_API_KEY": "", "APP_PASSWORD": ""}
        )
        no_keys.start()
        self.addCleanup(no_keys.stop)
        self.client = TestClient(create_app(InMemoryRepository()))

    def disrupt(self, *events: dict, day: int = 3, **options) -> dict:
        response = self.client.post(
            "/api/disrupt",
            json={
                "scenario_id": "test",
                "cutoff_day": day,
                "events": list(events),
                "run_mitigation_simulations": False,
                **options,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        plan = response.json()
        self.assertTrue(plan["has_solution"], plan["message"])
        self.check_rules(plan)
        return plan

    def check_rules(self, plan: dict) -> None:
        """No engineer does two things at once or works on leave, and steps keep their order."""
        tasks = plan["tasks"]
        for i, a in enumerate(tasks):
            for b in tasks[i + 1 :]:
                apart = a["end_day"] <= b["start_day"] or b["end_day"] <= a["start_day"]
                if a["assigned_engineer"] == b["assigned_engineer"]:
                    self.assertTrue(apart, (a, b))
        for lw in plan["leave_windows"]:
            for t in tasks:
                if t["assigned_engineer"] == lw["engineer_id"]:
                    self.assertTrue(
                        t["end_day"] <= lw["start_day"] - 1 or t["start_day"] >= lw["end_day"], t
                    )
        by_key = {(t["order_id"], t["task_name"]): t for t in tasks}
        for (order_id, skill), task in by_key.items():
            if skill in CANONICAL_SKILLS[1:]:
                previous = by_key[(order_id, CANONICAL_SKILLS[CANONICAL_SKILLS.index(skill) - 1])]
                self.assertGreaterEqual(task["start_day"], previous["end_day"])

    def approve(self, plan: dict) -> dict:
        response = self.client.post(
            "/api/schedule/approve", json={"plan_id": plan["plan_id"], "approved_by": "Asha"}
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["active"]

    @staticmethod
    def find(plan: dict, order_id: str, task_name: str) -> dict:
        return next(
            t for t in plan["tasks"] if (t["order_id"], t["task_name"]) == (order_id, task_name)
        )


class TestLeave(ApiCase):
    def test_overlapping_leave_is_merged(self) -> None:
        once = self.disrupt(leave("E1", 3, 6))
        score = once["objective_weighted_tardiness_days"]
        overlapping = self.disrupt(leave("E1", 3, 5), leave("E1", 4, 6))
        self.assertEqual(overlapping["objective_weighted_tardiness_days"], score)
        self.assertEqual(
            overlapping["engineer_utilization"][0]["available_days"],
            once["engineer_utilization"][0]["available_days"],
        )
        self.disrupt(leave("E1", 3, 5), {"event_type": "SYSTEM_OUTAGE", "start_day": 4, "end_day": 4})

    def test_leave_before_the_replan_day_means_the_work_did_not_happen(self) -> None:
        # Baseline: Anil sizes ORD-103 on Days 2-4, so leave on Days 3-5 stops it after one day.
        plan = self.disrupt(leave("E1", 3, 5), day=5)
        self.assertGreaterEqual(self.find(plan, "ORD-103", THERMAL)["start_day"], 4)
        self.assertEqual([s["duration_days"] for s in plan["interrupted_segments"]], [1.0])

        # Away from Day 1: ORD-101 was not sized, so its CAD work cannot have started either.
        plan = self.disrupt(leave("E1", 1, 5))
        self.assertGreaterEqual(self.find(plan, "ORD-101", CAD)["start_day"], 2)
        self.assertEqual(plan["interrupted_segments"], [])


class TestStartedWork(ApiCase):
    def test_longer_running_task_moves_its_end(self) -> None:
        plan = self.disrupt(task_event("TASK_DURATION_INCREASED", "ORD-103", THERMAL, delta_days=4))
        self.assertEqual(self.find(plan, "ORD-103", THERMAL)["end_day"], 8.0)
        self.assertGreater(plan["objective_weighted_tardiness_days"], 12.5)

        # Rohan's 6 days take 7.5 days as a second skill.
        plan = self.disrupt(task_event("TASK_DURATION_INCREASED", "ORD-102", THERMAL, delta_days=4))
        self.assertEqual(self.find(plan, "ORD-102", THERMAL)["end_day"], 7.5)

    def test_finished_task_cannot_get_longer(self) -> None:
        response = self.client.post(
            "/api/disrupt",
            json={
                "scenario_id": "test",
                "cutoff_day": 3,
                "events": [
                    task_event("TASK_DURATION_INCREASED", "ORD-101", THERMAL, delta_days=1)
                ],
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("rework", response.json()["detail"])

    def test_rework_on_a_finished_task_is_planned(self) -> None:
        plan = self.disrupt(task_event("REWORK_TASK_ADDED", "ORD-101", THERMAL, duration_days=3))
        rework = self.find(plan, "ORD-101", f"{THERMAL} (rework)")
        self.assertEqual(rework["duration_days"], 3.0)
        self.assertGreaterEqual(rework["start_day"], 2.0)
        self.assertGreaterEqual(self.find(plan, "ORD-101", PIPING)["start_day"], rework["end_day"])

    def test_rework_survives_a_second_replan(self) -> None:
        first = self.disrupt(task_event("REWORK_TASK_ADDED", "ORD-101", THERMAL, duration_days=3))
        self.approve(first)
        for day in (3, 5, 9):
            again = self.disrupt(leave("E5", 12, 12), day=day, continue_from_approved=True)
            rework = [t for t in again["tasks"] if "(rework" in t["task_name"]]
            self.assertEqual([t["duration_days"] for t in rework], [3.0])

    def test_running_task_can_finish_early(self) -> None:
        plan = self.disrupt(
            task_event("TASK_COMPLETED_EARLY", "ORD-103", THERMAL, completed_day=2)
        )
        self.assertEqual(self.find(plan, "ORD-103", THERMAL)["end_day"], 2.0)

    def test_step_that_has_not_started_cannot_be_finished(self) -> None:
        event = task_event("TASK_COMPLETED_EARLY", "ORD-103", DRAWINGS, completed_day=2)
        response = self.client.post(
            "/api/disrupt", json={"scenario_id": "test", "cutoff_day": 3, "events": [event]}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("has not started", response.json()["detail"])

    def test_early_finish_of_a_later_step_still_waits_for_earlier_steps(self) -> None:
        # Leave pushes the thermal sizing back; the shorter CAD step has to move with it.
        plan = self.disrupt(
            leave("E1", 3, 5),
            task_event("TASK_COMPLETED_EARLY", "ORD-103", CAD, completed_day=6),
        )
        self.assertEqual(self.find(plan, "ORD-103", CAD)["duration_days"], 2.0)

    def test_replan_leaves_no_avoidable_idle_gap(self) -> None:
        # Several finished steps end at the same time, and the clean-up pass must still run.
        with self.assertNoLogs("chiller_optimizer.scheduler", level="WARNING"):
            plan = self.disrupt(leave("E1", 3, 5))
        self.assertLessEqual(self.find(plan, "ORD-101", DRAWINGS)["end_day"], 7.5)

    def test_cancelled_order_stops_at_once(self) -> None:
        plan = self.disrupt({"event_type": "ORDER_CANCELLED", "order_id": "ORD-103"})
        self.assertEqual(self.find(plan, "ORD-103", THERMAL)["end_day"], 2.0)


class TestLongDelaysAndOvertime(ApiCase):
    def test_long_delays_still_have_a_plan(self) -> None:
        plan = self.disrupt(
            task_event("SUPPLIER_INFORMATION_DELAYED", "ORD-104", THERMAL, available_day=90)
        )
        self.assertGreaterEqual(self.find(plan, "ORD-104", THERMAL)["start_day"], 89)
        plan = self.disrupt(
            {
                "event_type": "SOFTWARE_UNAVAILABLE",
                "skill": ELECTRICAL,
                "start_day": 3,
                "end_day": 60,
            }
        )
        self.assertGreaterEqual(self.find(plan, "ORD-101", ELECTRICAL)["start_day"], 60)

    def test_overtime_only_counts_inside_its_window(self) -> None:
        def score(end_day: int) -> float:
            return self.disrupt(
                {
                    "event_type": "OVERTIME_APPROVED",
                    "engineer_id": "E3",
                    "start_day": 3,
                    "end_day": end_day,
                    "extra_capacity_days": 0.5,
                }
            )["objective_weighted_tardiness_days"]

        long, short = score(40), score(3)
        self.assertLess(long, short)
        self.assertLessEqual(short, 12.5)


class TestRepeatedReplans(ApiCase):
    def test_second_disruption_keeps_the_first_one(self) -> None:
        preset = self.client.get("/api/presets/scenario2-events").json()["events"]
        first = self.disrupt(*preset)
        self.approve(first)
        second = self.disrupt(leave("E3", 8, 9), day=7, continue_from_approved=True)
        self.assertEqual(second["baseline_weighted_tardiness_days"], 28.0)
        self.assertIn("ORD-105", {s["order_id"] for s in second["order_summaries"]})
        for task in first["tasks"]:
            if task["end_day"] <= 6:
                self.assertIn(task, second["tasks"])
        self.assertEqual({e["event_type"] for e in second["audit_log"]}, {"ENGINEER_LEAVE"})

        self.approve(second)
        third = self.disrupt(
            {"event_type": "ORDER_CANCELLED", "order_id": "ORD-105"},
            day=8,
            continue_from_approved=True,
        )
        self.assertNotIn("ORD-105", {s["order_id"] for s in third["order_summaries"]})
        self.assertEqual(len(third["leave_windows"]), 2)

    def test_an_earlier_day_is_refused(self) -> None:
        self.approve(self.disrupt(leave("E1", 5, 6), day=5))
        response = self.client.post(
            "/api/disrupt",
            json={
                "scenario_id": "test",
                "cutoff_day": 3,
                "events": [leave("E2", 3, 3)],
                "continue_from_approved": True,
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Day 5", response.json()["detail"])


class TestApprovalAndInput(ApiCase):
    def test_only_calculated_and_current_plans_can_be_approved(self) -> None:
        body = {"plan_id": "invented", "approved_by": "Asha"}
        self.assertEqual(self.client.post("/api/schedule/approve", json=body).status_code, 409)

        plan = self.client.get("/api/schedule/auto-preview").json()
        self.assertEqual(self.approve(plan)["approved_by"], "Asha")
        self.client.delete("/api/orders/ORD-104")
        body["plan_id"] = plan["plan_id"]
        self.assertEqual(self.client.post("/api/schedule/approve", json=body).status_code, 409)
        self.assertTrue(self.client.get("/api/schedule/active").json()["active"]["outdated"])
        response = self.client.post(
            "/api/disrupt",
            json={
                "scenario_id": "test",
                "cutoff_day": 3,
                "events": [leave("E2", 3, 3)],
                "continue_from_approved": True,
            },
        )
        self.assertEqual(response.status_code, 409)

    def test_order_ids(self) -> None:
        order = self.client.get("/api/orders").json()["orders"][0]
        blank = self.client.post("/api/orders", json={**order, "order_id": "   "})
        self.assertEqual(blank.status_code, 422)
        too_big = {**order, "order_id": "BIG", "priority_weight": 10**17}
        self.assertEqual(self.client.post("/api/orders", json=too_big).status_code, 422)

        slash = {**order, "order_id": "ORD/9"}
        self.assertEqual(self.client.post("/api/orders", json=slash).status_code, 201)
        self.assertEqual(self.client.put("/api/orders/ORD%2F9", json=slash).status_code, 200)
        self.assertEqual(self.client.delete("/api/orders/ORD%2F9").status_code, 200)

    def test_login_is_required_when_a_password_is_set(self) -> None:
        with patch.dict("os.environ", {"APP_PASSWORD": "secret"}):
            client = TestClient(create_app(InMemoryRepository()))
        self.assertTrue(client.get("/api/health").json()["login_required"])
        self.assertEqual(client.get("/api/orders").status_code, 401)
        self.assertEqual(client.get("/api/orders", auth=("Asha", "wrong")).status_code, 401)
        bad = {"Authorization": "Basic " + base64.b64encode(b"\xff").decode()}
        self.assertEqual(client.get("/api/orders", headers=bad).status_code, 401)
        plan = client.get("/api/schedule/auto-preview", auth=("Asha", "secret")).json()
        approved = client.post(
            "/api/schedule/approve",
            json={"plan_id": plan["plan_id"], "approved_by": "Someone else"},
            auth=("Asha", "secret"),
        )
        self.assertEqual(approved.json()["active"]["approved_by"], "Asha")


class TestQuestionsAndText(ApiCase):
    def ask(self, question: str, **context) -> str:
        response = self.client.post(
            "/api/assistant/ask", json={"question": question, **context}
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["answer"]

    def test_simple_questions(self) -> None:
        self.assertIn("due Day 15", self.ask("What is the due date of ORD-104?"))
        self.assertIn("5 engineers", self.ask("How many engineers do I have?"))
        self.assertIn("Rohan (slower, up to 200 TR)", self.ask("Who can do thermal sizing?"))
        self.assertIn("Try:", self.ask("asdf"))

    def test_answers_match_the_selected_resume_option(self) -> None:
        events = self.client.get("/api/presets/scenario2-events").json()["events"]
        for resume, score in ((False, "28"), (True, "23")):
            answer = self.ask(
                "What is the main bottleneck?", events=events, resume_interrupted=resume
            )
            self.assertIn(f"from {score}d", answer)

    def test_common_phrases(self) -> None:
        def first_event(text: str) -> dict:
            response = self.client.post(
                "/api/disrupt/parse-text", json={"text": text, "cutoff_day": 3}
            )
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["batch"]["events"][0]

        event = first_event("Priya is sick tomorrow")
        self.assertEqual((event["engineer_id"], event["start_day"]), ("E2", 4))
        self.assertEqual(first_event("Sneha not available day 5")["engineer_id"], "E4")
        self.assertEqual(first_event("make ORD-104 critical")["priority_weight"], 4)


class TestWaitingTime(ApiCase):
    def test_waiting_is_reported(self) -> None:
        plan = self.client.get("/api/schedule/auto-preview").json()
        waiting = {r["skill"]: r["waiting_days"] for r in plan["analytics"]["waiting"]}
        for order in plan["order_summaries"]:
            tasks = [t for t in plan["tasks"] if t["order_id"] == order["order_id"]]
            order["waited"] = order["completion_day"] - sum(t["duration_days"] for t in tasks)
        self.assertEqual(sum(waiting.values()), sum(o["waited"] for o in plan["order_summaries"]))


if __name__ == "__main__":
    unittest.main()
