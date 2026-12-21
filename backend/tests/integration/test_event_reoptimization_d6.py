"""Phase D6 integration tests for management mitigation events."""

from __future__ import annotations

import unittest
from pathlib import Path

from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.disruption_engine import (
    D6_SUPPORTED_EVENT_TYPES,
    EventManager,
    EventValidator,
    PlanningDataUpdater,
    ScheduleReoptimizer,
)
from chiller_optimizer.disruption_engine.events import ALL_EVENT_TYPES
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"


class TestEventReoptimizationPhaseD6(unittest.TestCase):
    """Covers D04, D21, D22, D23, D24, temp engineer, subcontractor removal, and full catalog."""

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
            supported_event_types=D6_SUPPORTED_EVENT_TYPES,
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

    def test_all_30_event_types_supported_in_d6(self) -> None:
        self.assertEqual(D6_SUPPORTED_EVENT_TYPES, ALL_EVENT_TYPES)

    def test_d04_skill_updated_with_effective_day_gate(self) -> None:
        # E2 gains Electrical & PLC as SECONDARY effective Day 10 -> cannot start before Day 9.0.
        _, reopt = self._run_batch(
            {
                "scenario_id": "d04_skill",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "ENGINEER_SKILL_UPDATED",
                        "engineer_id": "E2",
                        "skill": "Electrical & PLC",
                        "proficiency": "SECONDARY",
                        "effective_day": 10,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        for task in reopt.result.tasks:
            if task.assigned_engineer == "E2" and task.task_name == "Electrical & PLC":
                self.assertGreaterEqual(task.start_day, 9.0)

    def test_d24_cross_training_completed_enables_assignment(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d24_cross_train",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "CROSS_TRAINING_COMPLETED",
                        "engineer_id": "E4",
                        "skill": "Electrical & PLC",
                        "proficiency": "PRIMARY",
                        "effective_day": 3,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        e4 = next(e for e in reopt.state.engineers_dataset.engineers if e.engineer_id == "E4")
        self.assertIn("Electrical & PLC", e4.primary_skills)

    def test_d21_overtime_approved_improves_or_keeps_objective(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d21_ot",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "OVERTIME_APPROVED",
                        "engineer_id": "E5",
                        "start_day": 3,
                        "end_day": 15,
                        "extra_capacity_days": 0.5,
                        "reason": "Management approved overtime on Electrical",
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        self.assertEqual(len(reopt.state.approved_overtime), 1)
        self.assertLessEqual(
            reopt.result.objective_weighted_tardiness_days,
            self.baseline.objective_weighted_tardiness_days,
        )

    def test_d22_overtime_rejected_removes_approval(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d22_ot_reject",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "OVERTIME_APPROVED",
                        "engineer_id": "E5",
                        "start_day": 3,
                        "end_day": 10,
                        "extra_capacity_days": 0.5,
                    },
                    {
                        "event_type": "OVERTIME_REJECTED",
                        "engineer_id": "E5",
                        "start_day": 3,
                        "end_day": 10,
                    },
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        self.assertEqual(len(reopt.state.approved_overtime), 0)

    def test_d23_subcontractor_added_and_removed(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d23_sub",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "SUBCONTRACTOR_ADDED",
                        "engineer_id": "SUB-1",
                        "name": "External Electrical Co",
                        "primary_skills": ["Electrical & PLC"],
                        "secondary_skills": [],
                        "start_day": 4,
                        "end_day": 15,
                        "cost_per_day": 500.0,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        self.assertEqual(reopt.state.resource_costs_per_day["SUB-1"], 500.0)
        self.assertLessEqual(
            reopt.result.objective_weighted_tardiness_days,
            self.baseline.objective_weighted_tardiness_days,
        )

        # Removal effective Day 5 ensures no SUB-1 task ends after Day 4.0 (tick 8).
        _, reopt_removed = self._run_batch(
            {
                "scenario_id": "d23_sub_rm",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "SUBCONTRACTOR_ADDED",
                        "engineer_id": "SUB-1",
                        "name": "External Electrical Co",
                        "primary_skills": ["Electrical & PLC"],
                        "secondary_skills": [],
                        "start_day": 3,
                        "end_day": 15,
                    },
                    {
                        "event_type": "SUBCONTRACTOR_REMOVED",
                        "engineer_id": "SUB-1",
                        "effective_day": 5,
                    },
                ],
            }
        )
        self.assertTrue(reopt_removed.result.has_solution)
        for task in reopt_removed.result.tasks:
            if task.assigned_engineer == "SUB-1":
                self.assertLessEqual(task.end_day, 4.0)

    def test_temporary_engineer_added(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "temp_eng",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "TEMPORARY_ENGINEER_ADDED",
                        "engineer_id": "TEMP-1",
                        "name": "Shared Thermal Engineer",
                        "primary_skills": ["Thermal Sizing"],
                        "secondary_skills": [],
                        "start_day": 3,
                        "end_day": 12,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        self.assertIn(
            "TEMP-1",
            {e.engineer_id for e in reopt.state.engineers_dataset.engineers},
        )


if __name__ == "__main__":
    unittest.main()
