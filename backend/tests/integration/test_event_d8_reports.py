"""Phase D8 end-to-end tests for simulation-backed mitigations and reports."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from chiller_optimizer.cli import main as cli_main
from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.disruption_engine import (
    EventManager,
    MitigationRecommendationEngine,
    PlanningDataUpdater,
    ScheduleComparator,
    ScheduleReoptimizer,
    load_event_batch,
)
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"
EVENTS_S2_PATH = DATA_DIR / "events_scenario2.json"


class TestMitigationsAndReportsPhaseD8(unittest.TestCase):
    """Covers simulation-backed recommendations, NOT_SIMULATED labels, and full CLI outputs."""

    def setUp(self) -> None:
        self.orders_ds = load_orders(ORDERS_PATH)
        self.engineers_ds = load_engineers(ENGINEERS_PATH)
        self.cfg = SolverConfig(random_seed=42, time_limit_seconds=30.0)
        self.baseline = solve_baseline_schedule(self.orders_ds, self.engineers_ds, self.cfg)
        batch = load_event_batch(
            EVENTS_S2_PATH,
            existing_order_ids={o.order_id for o in self.orders_ds.orders},
            valid_engineer_ids={e.engineer_id for e in self.engineers_ds.engineers},
        )
        manager = EventManager()
        self.state = PlanningDataUpdater().apply_batch(
            self.orders_ds, self.engineers_ds, batch, event_manager=manager
        )
        self.reopt = ScheduleReoptimizer().reoptimize(
            self.baseline, self.state, self.cfg, event_manager=manager
        )
        self.comparison = ScheduleComparator().compare(self.baseline, self.reopt)

    def test_simulated_mitigations_report_real_solver_deltas(self) -> None:
        recs = MitigationRecommendationEngine().evaluate(
            self.baseline, self.reopt, self.comparison, self.cfg, run_simulations=True
        )
        self.assertGreaterEqual(len(recs), 2)
        base_obj = float(self.reopt.result.objective_weighted_tardiness_days or 0.0)
        for rec in recs:
            self.assertTrue(rec.simulation_status.startswith("SIMULATED_"))
            self.assertIsNotNone(rec.simulated_weighted_tardiness_days)
            self.assertAlmostEqual(
                rec.delta_vs_disruption_days,
                rec.simulated_weighted_tardiness_days - base_obj,
                places=6,
            )

    def test_thermal_backup_is_recommended_and_best_option_comes_first(self) -> None:
        recs = MitigationRecommendationEngine().evaluate(
            self.baseline, self.reopt, self.comparison, self.cfg, run_simulations=True
        )
        deltas = [r.delta_vs_disruption_days for r in recs]
        self.assertEqual(deltas, sorted(deltas))
        thermal = next(r for r in recs if r.affected_target == "skill:Thermal Sizing")
        self.assertEqual(thermal.delta_vs_disruption_days, -9.0)
        training = next(r for r in recs if r.category == "CROSS_TRAINING")
        self.assertNotIn("E5", training.affected_target)

    def test_unsimulated_mitigations_labeled_not_simulated(self) -> None:
        recs = MitigationRecommendationEngine().evaluate(
            self.baseline, self.reopt, self.comparison, self.cfg, run_simulations=False
        )
        self.assertGreaterEqual(len(recs), 2)
        for rec in recs:
            self.assertEqual(rec.simulation_status, "NOT_SIMULATED")
            self.assertIsNone(rec.simulated_weighted_tardiness_days)
            self.assertIsNone(rec.delta_vs_disruption_days)

    def test_cli_disrupt_generates_all_7_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            code = cli_main(
                [
                    "disrupt",
                    "--events",
                    str(EVENTS_S2_PATH),
                    "--orders",
                    str(ORDERS_PATH),
                    "--engineers",
                    str(ENGINEERS_PATH),
                    "--output-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(code, 0)
            for suffix in (
                "schedule.csv",
                "metadata.json",
                "comparison.csv",
                "impact_report.md",
                "recommendations.md",
                "audit.json",
                "gantt.html",
            ):
                target = out_dir / f"scenario2_original_{suffix}"
                self.assertTrue(target.exists(), msg=f"Missing {target.name}")
                self.assertGreater(target.stat().st_size, 50)


if __name__ == "__main__":
    unittest.main()
