"""Tests verifying audit fixes and data-driven behavior (no hardcoding)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.duration import coordinate_to_ticks
from chiller_optimizer.models import Engineer, EngineersDataset, Order, OrdersDataset
from chiller_optimizer.scheduler import SolverConfig, estimate_horizon_days, solve_baseline_schedule
from chiller_optimizer.visualization import export_gantt_html

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"


class TestDynamicDataAndCleanup(unittest.TestCase):
    """Verify adding engineers/orders, dynamic multiplier label, auto-horizon, and reproducibility."""

    def setUp(self) -> None:
        self.orders_ds = load_orders(ORDERS_PATH)
        self.engineers_ds = load_engineers(ENGINEERS_PATH)

    def test_coordinate_to_ticks_allows_zero(self) -> None:
        self.assertEqual(coordinate_to_ticks(0), 0)
        self.assertEqual(coordinate_to_ticks(0.0), 0)
        self.assertEqual(coordinate_to_ticks(2.5), 5)
        with self.assertRaises(ValueError):
            coordinate_to_ticks(-0.5)

    def test_dynamic_new_engineer_and_order_work_without_code_changes(self) -> None:
        extra_eng = Engineer(
            engineer_id="E6",
            name="Meera",
            primary_skills=("Electrical & PLC",),
            secondary_skills=("Thermal Sizing",),
        )
        extended_engineers = EngineersDataset(
            secondary_skill_multiplier=self.engineers_ds.secondary_skill_multiplier,
            engineers=self.engineers_ds.engineers + (extra_eng,),
        )
        extra_order = Order(
            order_id="ORD-999",
            chiller_type="Custom 150 TR Test",
            capacity_tr=150,
            priority_weight=3,
            due_day=14,
            task_durations_days={
                "Thermal Sizing": 1.0,
                "3D CAD Modeling": 1.5,
                "Sheet Metal & Piping": 1.5,
                "Electrical & PLC": 1.0,
                "2D Manufacturing Drawings": 1.0,
            },
        )
        extended_orders = OrdersDataset(
            scenario="custom",
            start_day=1,
            orders=self.orders_ds.orders + (extra_order,),
        )

        res = solve_baseline_schedule(extended_orders, extended_engineers, SolverConfig(random_seed=7))
        self.assertTrue(res.has_solution)
        self.assertEqual(len(res.tasks), 25)
        self.assertIn("ORD-999", {t.order_id for t in res.tasks})

    def test_gantt_uses_dynamic_secondary_multiplier_label(self) -> None:
        custom_engineers = EngineersDataset(
            secondary_skill_multiplier=1.5,
            engineers=self.engineers_ds.engineers,
        )
        res = solve_baseline_schedule(self.orders_ds, custom_engineers, SolverConfig(random_seed=42))
        self.assertTrue(res.has_solution)
        self.assertTrue(any(t.is_secondary_skill for t in res.tasks))

        with tempfile.TemporaryDirectory() as tmp:
            html_path = export_gantt_html(
                res,
                self.orders_ds,
                custom_engineers,
                Path(tmp) / "custom_mult.html",
            )
            html = html_path.read_text(encoding="utf-8")
            self.assertIn("Secondary (1.5x)", html)
            self.assertNotIn("Secondary (1.25x)", html)

    def test_auto_horizon_scales_with_workload(self) -> None:
        h = estimate_horizon_days(self.orders_ds, self.engineers_ds)
        self.assertGreaterEqual(h, 40)

    def test_reproducible_solution_with_same_seed(self) -> None:
        cfg = SolverConfig(random_seed=42)
        res1 = solve_baseline_schedule(self.orders_ds, self.engineers_ds, cfg)
        res2 = solve_baseline_schedule(self.orders_ds, self.engineers_ds, cfg)
        self.assertEqual(
            res1.objective_weighted_tardiness_ticks,
            res2.objective_weighted_tardiness_ticks,
        )
        self.assertEqual(res1.tasks, res2.tasks)


if __name__ == "__main__":
    unittest.main()
