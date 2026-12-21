"""Phase D4 integration tests for cancellation, blocking, rework, early completion, and availability."""

from __future__ import annotations

import unittest
from pathlib import Path

from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.disruption_engine import (
    D4_SUPPORTED_EVENT_TYPES,
    EventManager,
    EventValidator,
    PlanningDataUpdater,
    ScheduleReoptimizer,
)
from chiller_optimizer.models import TICKS_PER_DAY
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"


class TestEventReoptimizationPhaseD4(unittest.TestCase):
    """Covers D03, ENGINEER_RETURNED, D10, D13, D14, D15, and D16."""

    def setUp(self) -> None:
        self.orders_ds = load_orders(ORDERS_PATH)
        self.engineers_ds = load_engineers(ENGINEERS_PATH)
        self.order_ids = {o.order_id for o in self.orders_ds.orders}
        self.engineer_ids = {e.engineer_id for e in self.engineers_ds.engineers}
        self.cfg = SolverConfig(random_seed=42, time_limit_seconds=30.0)
        self.baseline = solve_baseline_schedule(self.orders_ds, self.engineers_ds, self.cfg)

    def _run_batch(self, raw_batch: dict) -> tuple[EventManager, object]:
        batch = EventValidator(
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
            supported_event_types=D4_SUPPORTED_EVENT_TYPES,
        ).validate_batch_dict(raw_batch)
        manager = EventManager()
        state = PlanningDataUpdater().apply_batch(
            self.orders_ds,
            self.engineers_ds,
            batch,
            event_manager=manager,
        )
        reopt = ScheduleReoptimizer().reoptimize(
            self.baseline, state, self.cfg, event_manager=manager
        )
        return manager, reopt

    def test_d03_engineer_unavailable_during_ongoing_task(self) -> None:
        # In baseline, E1 runs ORD-103 Thermal Sizing [1.0, 4.0) straddling Day 3 (tick 4).
        _, reopt = self._run_batch(
            {
                "scenario_id": "d03_unavail",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "ENGINEER_UNAVAILABLE",
                        "engineer_id": "E1",
                        "start_day": 3,
                        "end_day": 5,
                        "reason": "Medical absence",
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        for task in reopt.result.tasks:
            if task.assigned_engineer == "E1":
                self.assertFalse(
                    task.start_tick < 5 * TICKS_PER_DAY and task.end_tick > 2 * TICKS_PER_DAY
                )

    def test_engineer_returned_restores_availability(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "eng_return",
                "cutoff_day": 3,
                "events": [
                    {"event_type": "ENGINEER_LEAVE", "engineer_id": "E1", "start_day": 3, "end_day": 8},
                    {"event_type": "ENGINEER_RETURNED", "engineer_id": "E1", "return_day": 4},
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        self.assertEqual(len(reopt.state.leave_windows), 1)
        self.assertEqual(reopt.state.leave_windows[0].end_day, 3)

    def test_d10_order_cancelled_preserves_frozen_and_drops_unfinished(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d10_cancel",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "ORDER_CANCELLED",
                        "order_id": "ORD-104",
                        "reason": "Customer cancelled order",
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        self.assertIn("ORD-104", reopt.state.cancelled_order_ids)
        self.assertNotIn("ORD-104", {s.order_id for s in reopt.result.order_summaries})
        # Cancelled order frees capacity so total weighted tardiness should improve.
        self.assertLess(
            reopt.result.objective_weighted_tardiness_days,
            self.baseline.objective_weighted_tardiness_days,
        )

    def test_d13_task_blocked_delays_start(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d13_blocked",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "TASK_BLOCKED",
                        "order_id": "ORD-102",
                        "task_name": "Electrical & PLC",
                        "blocked_until_day": 12,
                        "reason": "Awaiting client approval",
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        elec = next(
            t
            for t in reopt.result.tasks
            if t.order_id == "ORD-102" and t.task_name == "Electrical & PLC"
        )
        self.assertGreaterEqual(elec.start_day, 12.0)

    def test_d14_task_unblocked_restores_eligibility(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d14_unblocked",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "TASK_BLOCKED",
                        "order_id": "ORD-102",
                        "task_name": "Electrical & PLC",
                        "blocked_until_day": 15,
                    },
                    {
                        "event_type": "TASK_UNBLOCKED",
                        "order_id": "ORD-102",
                        "task_name": "Electrical & PLC",
                    },
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        self.assertEqual(reopt.state.task_earliest_start_ticks, {})

    def test_d15_task_completed_early_releases_downstream(self) -> None:
        # In baseline, ORD-103 3D CAD Modeling is [4.0, 8.0); finish early at Day 6.0.
        _, reopt = self._run_batch(
            {
                "scenario_id": "d15_early",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "TASK_COMPLETED_EARLY",
                        "order_id": "ORD-103",
                        "task_name": "3D CAD Modeling",
                        "completed_day": 6.0,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        cad = next(
            t
            for t in reopt.result.tasks
            if t.order_id == "ORD-103" and t.task_name == "3D CAD Modeling"
        )
        self.assertEqual(cad.end_day, 6.0)

    def test_d16_rework_task_added_extends_duration(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d16_rework",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "REWORK_TASK_ADDED",
                        "order_id": "ORD-103",
                        "task_name": "Electrical & PLC",
                        "duration_days": 1.5,
                        "reason": "Panel layout revision",
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        elec = next(
            t
            for t in reopt.result.tasks
            if t.order_id == "ORD-103" and t.task_name == "Electrical & PLC"
        )
        # Base 3.0d + 1.5d rework = 4.5d
        self.assertEqual(elec.duration_days, 4.5)


if __name__ == "__main__":
    unittest.main()
