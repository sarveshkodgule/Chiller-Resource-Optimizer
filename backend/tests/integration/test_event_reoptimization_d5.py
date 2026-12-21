"""Phase D5 integration tests for operational and resource disruption events."""

from __future__ import annotations

import unittest
from pathlib import Path

from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.disruption_engine import (
    D5_SUPPORTED_EVENT_TYPES,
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


class TestEventReoptimizationPhaseD5(unittest.TestCase):
    """Covers D17, WORKING_DAY_ADDED, D18, D19, D20, workstation failure, and outage."""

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
            supported_event_types=D5_SUPPORTED_EVENT_TYPES,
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

    def test_d17_working_day_cancelled_blocks_all_engineers(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d17_holiday",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "WORKING_DAY_CANCELLED",
                        "day": 6,
                        "reason": "Company shutdown",
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        d6_start = 5 * TICKS_PER_DAY
        d6_end = 6 * TICKS_PER_DAY
        for task in reopt.result.tasks:
            self.assertFalse(task.start_tick < d6_end and task.end_tick > d6_start)

    def test_working_day_added_restores_cancelled_day(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "day_restored",
                "cutoff_day": 3,
                "events": [
                    {"event_type": "WORKING_DAY_CANCELLED", "day": 6},
                    {"event_type": "WORKING_DAY_ADDED", "day": 6},
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        self.assertEqual(len(reopt.state.leave_windows), 0)

    def test_d18_d19_skill_blackout_for_equipment_and_software(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d18_d19_blackout",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "SOFTWARE_UNAVAILABLE",
                        "skill": "3D CAD Modeling",
                        "start_day": 5,
                        "end_day": 6,
                        "reason": "CAD license outage",
                    },
                    {
                        "event_type": "EQUIPMENT_UNAVAILABLE",
                        "skill": "Electrical & PLC",
                        "start_day": 8,
                        "end_day": 8,
                        "reason": "Lab bench maintenance",
                    },
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        for task in reopt.result.tasks:
            if task.task_name == "3D CAD Modeling":
                self.assertFalse(task.start_tick < 6 * TICKS_PER_DAY and task.end_tick > 4 * TICKS_PER_DAY)
            if task.task_name == "Electrical & PLC":
                self.assertFalse(task.start_tick < 8 * TICKS_PER_DAY and task.end_tick > 7 * TICKS_PER_DAY)

    def test_workstation_unavailable_blocks_matching_skill(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "ws_down",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "WORKSTATION_UNAVAILABLE",
                        "skill": "3D CAD Modeling",
                        "start_day": 4,
                        "end_day": 5,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        frozen_keys = {(t.order_id, t.task_name) for t in reopt.freeze_partition.all_frozen}
        for task in reopt.result.tasks:
            if task.task_name == "3D CAD Modeling" and (task.order_id, task.task_name) not in frozen_keys:
                self.assertFalse(task.start_tick < 5 * TICKS_PER_DAY and task.end_tick > 3 * TICKS_PER_DAY)

    def test_d20_supplier_information_delayed(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d20_supplier",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "SUPPLIER_INFORMATION_DELAYED",
                        "order_id": "ORD-102",
                        "task_name": "Sheet Metal & Piping",
                        "available_day": 10,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        piping = next(
            t
            for t in reopt.result.tasks
            if t.order_id == "ORD-102" and t.task_name == "Sheet Metal & Piping"
        )
        self.assertGreaterEqual(piping.start_day, 9.0)

    def test_system_outage_blocks_all_engineers(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "net_outage",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "SYSTEM_OUTAGE",
                        "start_day": 7,
                        "end_day": 7,
                        "reason": "Network downtime",
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        for task in reopt.result.tasks:
            self.assertFalse(task.start_tick < 7 * TICKS_PER_DAY and task.end_tick > 6 * TICKS_PER_DAY)


if __name__ == "__main__":
    unittest.main()
