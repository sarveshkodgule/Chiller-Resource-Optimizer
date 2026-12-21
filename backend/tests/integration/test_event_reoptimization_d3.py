"""Phase D3 integration tests for order and task change events."""

from __future__ import annotations

import unittest
from pathlib import Path

from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.disruption_engine import (
    D3_SUPPORTED_EVENT_TYPES,
    EventManager,
    EventValidationError,
    EventValidator,
    PlanningDataUpdater,
    ScheduleReoptimizer,
)
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"


class TestEventReoptimizationPhaseD3(unittest.TestCase):
    """Covers D06, D07, D08, D09, D11, D12, and MANAGEMENT_PRIORITY_OVERRIDE."""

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
            supported_event_types=D3_SUPPORTED_EVENT_TYPES,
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

    def test_d06_order_priority_increases(self) -> None:
        manager, reopt = self._run_batch(
            {
                "scenario_id": "d06_prio_up",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "ORDER_PRIORITY_CHANGED",
                        "order_id": "ORD-104",
                        "priority_weight": 5,
                        "reason": "Escalated by customer",
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        ord_104 = next(o for o in reopt.state.orders_dataset.orders if o.order_id == "ORD-104")
        self.assertEqual(ord_104.priority_weight, 5)
        self.assertEqual(manager.history[0].status, "APPLIED")

    def test_d07_order_priority_decreases(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d07_prio_down",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "ORDER_PRIORITY_CHANGED",
                        "order_id": "ORD-103",
                        "priority_weight": 1,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        ord_103 = next(o for o in reopt.state.orders_dataset.orders if o.order_id == "ORD-103")
        self.assertEqual(ord_103.priority_weight, 1)

    def test_management_priority_override(self) -> None:
        manager, reopt = self._run_batch(
            {
                "scenario_id": "mgmt_override",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "MANAGEMENT_PRIORITY_OVERRIDE",
                        "order_id": "ORD-101",
                        "priority_weight": 6,
                        "reason": "Executive override",
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        ord_101 = next(o for o in reopt.state.orders_dataset.orders if o.order_id == "ORD-101")
        self.assertEqual(ord_101.priority_weight, 6)
        self.assertEqual(manager.history[0].event_type, "MANAGEMENT_PRIORITY_OVERRIDE")

    def test_d08_order_due_date_changed_updates_tardiness(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d08_due_change",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "ORDER_DUE_DATE_CHANGED",
                        "order_id": "ORD-103",
                        "due_day": 20,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        ord_103_sum = next(s for s in reopt.result.order_summaries if s.order_id == "ORD-103")
        self.assertEqual(ord_103_sum.due_day, 20)
        self.assertLess(
            reopt.result.objective_weighted_tardiness_days,
            self.baseline.objective_weighted_tardiness_days,
        )

    def test_d09_order_specification_changed_reevaluates_eligibility(self) -> None:
        # Increase ORD-104 capacity from 100 TR to 300 TR so E3 (<=200 TR) is excluded.
        _, reopt = self._run_batch(
            {
                "scenario_id": "d09_spec_change",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "ORDER_SPECIFICATION_CHANGED",
                        "order_id": "ORD-104",
                        "chiller_type": "300 TR Upgraded Brine",
                        "capacity_tr": 300,
                        "task_durations": {
                            "3D CAD Modeling": 3.0,
                        },
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        ord_104 = next(o for o in reopt.state.orders_dataset.orders if o.order_id == "ORD-104")
        self.assertEqual(ord_104.capacity_tr, 300)
        self.assertEqual(ord_104.task_durations_days["3D CAD Modeling"], 3.0)

    def test_d11_task_duration_increased(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d11_dur_inc",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "TASK_DURATION_INCREASED",
                        "order_id": "ORD-102",
                        "task_name": "Electrical & PLC",
                        "delta_days": 1.5,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        task = next(
            t
            for t in reopt.result.tasks
            if t.order_id == "ORD-102" and t.task_name == "Electrical & PLC"
        )
        self.assertEqual(task.duration_days, 3.5)

    def test_d12_task_duration_decreased(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d12_dur_dec",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "TASK_DURATION_DECREASED",
                        "order_id": "ORD-103",
                        "task_name": "Electrical & PLC",
                        "delta_days": 1.0,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        task = next(
            t
            for t in reopt.result.tasks
            if t.order_id == "ORD-103" and t.task_name == "Electrical & PLC"
        )
        self.assertEqual(task.duration_days, 2.0)

    def test_duration_decrease_below_zero_rejected(self) -> None:
        batch = EventValidator(
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
            supported_event_types=D3_SUPPORTED_EVENT_TYPES,
        ).validate_batch_dict(
            {
                "scenario_id": "d12_invalid",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "TASK_DURATION_DECREASED",
                        "order_id": "ORD-101",
                        "task_name": "Electrical & PLC",
                        "delta_days": 2.0,
                    }
                ],
            }
        )
        manager = EventManager()
        with self.assertRaisesRegex(EventValidationError, "must be > 0"):
            PlanningDataUpdater().apply_batch(
                self.orders_ds, self.engineers_ds, batch, event_manager=manager
            )
        self.assertEqual(manager.history[0].status, "REJECTED")


if __name__ == "__main__":
    unittest.main()
