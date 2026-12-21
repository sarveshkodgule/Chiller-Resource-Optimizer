"""Phase 2 integration tests for the Scenario 1 CP-SAT optimizer and exports."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from chiller_optimizer.cli import main as cli_main
from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.eligibility import evaluate_eligibility
from chiller_optimizer.export import (
    SCHEDULE_CSV_COLUMNS,
    export_schedule_csv,
    export_schedule_metadata,
    validate_schedule_csv,
)
from chiller_optimizer.models import CANONICAL_SKILLS, SolverStatus
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule
from chiller_optimizer.visualization import export_gantt_html

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"


class TestBaselineScheduler(unittest.TestCase):
    """Covers A1-11 through A1-15, A1-21, CSV schema, and Gantt generation."""

    def setUp(self) -> None:
        self.orders_ds = load_orders(ORDERS_PATH)
        self.engineers_ds = load_engineers(ENGINEERS_PATH)
        self.result = solve_baseline_schedule(
            self.orders_ds,
            self.engineers_ds,
            SolverConfig(horizon_days=40, time_limit_seconds=30.0, random_seed=42),
        )

    def test_solver_returns_solution_and_status(self) -> None:
        self.assertIn(self.result.status, (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE))
        self.assertTrue(self.result.has_solution)
        self.assertIsNotNone(self.result.objective_weighted_tardiness_days)

    def test_a1_11_each_task_assigned_exactly_once(self) -> None:
        expected = {
            (order.order_id, skill)
            for order in self.orders_ds.orders
            for skill in CANONICAL_SKILLS
        }
        actual = [(t.order_id, t.task_name) for t in self.result.tasks]
        self.assertEqual(len(actual), len(expected))
        self.assertEqual(set(actual), expected)

    def test_a1_12_sequential_dependency_holds(self) -> None:
        by_key = {(t.order_id, t.task_name): t for t in self.result.tasks}
        for order in self.orders_ds.orders:
            for i in range(len(CANONICAL_SKILLS) - 1):
                prev_task = by_key[(order.order_id, CANONICAL_SKILLS[i])]
                next_task = by_key[(order.order_id, CANONICAL_SKILLS[i + 1])]
                self.assertGreaterEqual(
                    next_task.start_tick,
                    prev_task.end_tick,
                    msg=f"{order.order_id}: {next_task.task_name} starts before {prev_task.task_name} ends.",
                )

    def test_a1_13_no_engineer_overlap(self) -> None:
        by_engineer: dict[str, list[tuple[int, int, str, str]]] = {}
        for task in self.result.tasks:
            by_engineer.setdefault(task.assigned_engineer, []).append(
                (task.start_tick, task.end_tick, task.order_id, task.task_name)
            )
        for eng_id, intervals in by_engineer.items():
            ordered = sorted(intervals, key=lambda item: (item[0], item[1]))
            for i in range(len(ordered) - 1):
                curr, nxt = ordered[i], ordered[i + 1]
                self.assertGreaterEqual(
                    nxt[0],
                    curr[1],
                    msg=f"Overlap for {eng_id}: {curr} and {nxt}",
                )

    def test_a1_14_skill_compatibility_and_duration_match(self) -> None:
        orders_by_id = {o.order_id: o for o in self.orders_ds.orders}
        eng_by_id = {e.engineer_id: e for e in self.engineers_ds.engineers}
        for task in self.result.tasks:
            decision = evaluate_eligibility(
                orders_by_id[task.order_id],
                task.task_name,
                eng_by_id[task.assigned_engineer],
                secondary_multiplier=self.engineers_ds.secondary_skill_multiplier,
            )
            self.assertTrue(decision.eligible)
            self.assertEqual(task.is_secondary_skill, decision.is_secondary_skill)
            self.assertEqual(task.duration_ticks, decision.duration_ticks)
            self.assertEqual(task.end_tick - task.start_tick, task.duration_ticks)

        # Rohan (E3) must never be assigned Thermal Sizing on ORD-103 (500 TR).
        ord_103_thermal = next(
            t
            for t in self.result.tasks
            if t.order_id == "ORD-103" and t.task_name == "Thermal Sizing"
        )
        self.assertNotEqual(ord_103_thermal.assigned_engineer, "E3")

    def test_a1_15_weighted_tardiness_recomputes_independently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = export_schedule_csv(self.result, Path(tmp) / "scenario1_schedule.csv")
            report = validate_schedule_csv(csv_path, self.orders_ds, self.engineers_ds)

            self.assertTrue(report.valid, msg=f"Validation errors: {report.errors}")
            self.assertEqual(report.row_count, 20)
            self.assertAlmostEqual(
                report.recomputed_weighted_tardiness_days,
                float(self.result.objective_weighted_tardiness_days or 0.0),
                places=9,
            )

            # Verify exact CSV column headers.
            header = csv_path.read_text(encoding="utf-8").splitlines()[0]
            self.assertEqual(tuple(header.split(",")), SCHEDULE_CSV_COLUMNS)

    def test_due_date_compliant_orders_have_zero_tardiness(self) -> None:
        for summary in self.result.order_summaries:
            if summary.completion_day <= summary.due_day:
                self.assertEqual(summary.tardiness_days, 0.0)
                self.assertEqual(summary.weighted_tardiness_days, 0.0)

    def test_gantt_html_generated_and_non_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gantt_path = export_gantt_html(
                self.result,
                self.orders_ds,
                self.engineers_ds,
                Path(tmp) / "scenario1_gantt.html",
            )
            self.assertTrue(gantt_path.exists())
            self.assertGreater(gantt_path.stat().st_size, 500)

    def test_a1_21_infeasible_horizon_returns_explicit_status_and_no_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            code = cli_main(
                [
                    "solve",
                    "--scenario",
                    "baseline",
                    "--orders",
                    str(ORDERS_PATH),
                    "--engineers",
                    str(ENGINEERS_PATH),
                    "--output-dir",
                    str(out_dir),
                    "--horizon-days",
                    "5",
                ]
            )
            self.assertEqual(code, 2)
            self.assertFalse((out_dir / "scenario1_schedule.csv").exists())
            self.assertFalse((out_dir / "scenario1_gantt.html").exists())
            meta_path = out_dir / "scenario1_metadata.json"
            self.assertTrue(meta_path.exists())
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(meta["status"], SolverStatus.INFEASIBLE.value)
            self.assertIsNone(meta["objective_weighted_tardiness_days"])

    def test_cli_solve_and_validate_output_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            solve_code = cli_main(
                [
                    "solve",
                    "--scenario",
                    "baseline",
                    "--orders",
                    str(ORDERS_PATH),
                    "--engineers",
                    str(ENGINEERS_PATH),
                    "--output-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(solve_code, 0)

            validate_code = cli_main(
                [
                    "validate-output",
                    "--scenario",
                    "baseline",
                    "--orders",
                    str(ORDERS_PATH),
                    "--engineers",
                    str(ENGINEERS_PATH),
                    "--output-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(validate_code, 0)

            # Confirm metadata export helper also works cleanly.
            meta_path = export_schedule_metadata(self.result, out_dir / "check_meta.json")
            self.assertTrue(meta_path.exists())


if __name__ == "__main__":
    unittest.main()
