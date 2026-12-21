"""Phase D7 integration tests for combined event batches, ImpactAnalyzer, and ScheduleComparator."""

from __future__ import annotations

import unittest
from pathlib import Path

from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.disruption_engine import (
    D6_SUPPORTED_EVENT_TYPES,
    EventManager,
    EventValidator,
    ImpactAnalyzer,
    PlanningDataUpdater,
    ScheduleComparator,
    ScheduleReoptimizer,
)
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"


class TestImpactAndComparatorPhaseD7(unittest.TestCase):
    """Covers D25 (combined event batch), ImpactAnalyzer, and D32 (ScheduleComparator)."""

    def setUp(self) -> None:
        self.orders_ds = load_orders(ORDERS_PATH)
        self.engineers_ds = load_engineers(ENGINEERS_PATH)
        self.order_ids = {o.order_id for o in self.orders_ds.orders}
        self.engineer_ids = {e.engineer_id for e in self.engineers_ds.engineers}
        self.cfg = SolverConfig(random_seed=42, time_limit_seconds=30.0)
        self.baseline = solve_baseline_schedule(self.orders_ds, self.engineers_ds, self.cfg)

    def test_d25_d32_combined_batch_impact_and_comparison(self) -> None:
        batch = EventValidator(
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
            supported_event_types=D6_SUPPORTED_EVENT_TYPES,
        ).validate_batch_dict(
            {
                "scenario_id": "d25_combined",
                "cutoff_day": 3,
                "events": [
                    {"event_type": "ENGINEER_LEAVE", "engineer_id": "E1", "start_day": 3, "end_day": 5},
                    {"event_type": "TASK_DURATION_INCREASED", "order_id": "ORD-102", "task_name": "3D CAD Modeling", "delta_days": 1.0},
                    {"event_type": "ORDER_DUE_DATE_CHANGED", "order_id": "ORD-103", "due_day": 19},
                    {"event_type": "OVERTIME_APPROVED", "engineer_id": "E5", "start_day": 3, "end_day": 15, "extra_capacity_days": 0.5},
                ],
            }
        )
        manager = EventManager()
        state = PlanningDataUpdater().apply_batch(
            self.orders_ds, self.engineers_ds, batch, event_manager=manager
        )
        reopt = ScheduleReoptimizer().reoptimize(
            self.baseline, state, self.cfg, event_manager=manager
        )
        self.assertTrue(reopt.result.has_solution)
        self.assertEqual(len(manager.history), 4)

        impact = ImpactAnalyzer().analyze(self.baseline, state, reopt.freeze_partition)
        self.assertIn("E1", impact.affected_engineers)
        self.assertIn("E5", impact.affected_engineers)
        self.assertIn("ORD-102", impact.affected_orders)
        self.assertIn("ORD-103", impact.affected_orders)
        self.assertIn("Electrical & PLC", impact.single_point_of_failure_skills)

        comp = ScheduleComparator().compare(self.baseline, reopt)
        self.assertEqual(comp.solver_status, reopt.result.status.value)
        self.assertEqual(comp.weighted_tardiness_before, self.baseline.objective_weighted_tardiness_days)
        self.assertEqual(comp.weighted_tardiness_after, reopt.result.objective_weighted_tardiness_days)
        self.assertAlmostEqual(
            comp.weighted_tardiness_delta,
            comp.weighted_tardiness_after - comp.weighted_tardiness_before,
            places=6,
        )
        self.assertEqual(len(comp.engineer_utilization), 5)
        self.assertEqual(comp.unassigned_tasks, ())
        self.assertEqual(comp.infeasible_tasks, ())
        self.assertIn("Electrical & PLC", comp.bottleneck_skills)


if __name__ == "__main__":
    unittest.main()
