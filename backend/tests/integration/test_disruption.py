"""Phase 3 integration tests for Scenario 2 disruption replanning."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from chiller_optimizer.cli import main as cli_main
from chiller_optimizer.data_loader import load_disruption, load_engineers, load_orders
from chiller_optimizer.disruption import compare_schedules, solve_disruption_schedule
from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    TICKS_PER_DAY,
    OrderSummary,
    ScheduleResult,
    SolverStatus,
)
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"
DISRUPTION_PATH = DATA_DIR / "scenario2_disruption.json"


class TestDisruptionReplanning(unittest.TestCase):
    """Covers A1-16, A1-17, A1-18, conflict-free replanning, comparison, and CLI."""

    def setUp(self) -> None:
        self.orders_ds = load_orders(ORDERS_PATH)
        self.engineers_ds = load_engineers(ENGINEERS_PATH)
        self.disruption_ds = load_disruption(
            DISRUPTION_PATH,
            existing_order_ids={o.order_id for o in self.orders_ds.orders},
            valid_engineer_ids={e.engineer_id for e in self.engineers_ds.engineers},
        )
        self.cfg = SolverConfig(random_seed=42, time_limit_seconds=30.0)
        self.baseline = solve_baseline_schedule(self.orders_ds, self.engineers_ds, self.cfg)
        self.plan = solve_disruption_schedule(
            self.baseline,
            self.orders_ds,
            self.engineers_ds,
            self.disruption_ds,
            self.cfg,
        )

    def test_disruption_solves_to_valid_solution(self) -> None:
        self.assertIn(self.plan.result.status, (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE))
        self.assertTrue(self.plan.result.has_solution)
        self.assertEqual(len(self.plan.result.tasks), 25)  # 5 orders x 5 tasks

    def test_a1_16_frozen_tasks_identical(self) -> None:
        replan_lookup = {
            (t.order_id, t.task_name): (t.assigned_engineer, t.start_tick, t.end_tick)
            for t in self.plan.result.tasks
        }
        self.assertGreater(len(self.plan.freeze_partition.frozen_completed), 0)
        for frozen in self.plan.freeze_partition.all_frozen:
            key = (frozen.order_id, frozen.task_name)
            self.assertEqual(
                replan_lookup[key],
                (frozen.assigned_engineer, frozen.start_tick, frozen.end_tick),
            )

    def test_a1_17_no_e1_work_overlaps_leave_days_3_to_5(self) -> None:
        leave_start_tick = (3 - 1) * TICKS_PER_DAY  # tick 4
        leave_end_tick = 5 * TICKS_PER_DAY  # tick 10
        for task in self.plan.result.tasks:
            if task.assigned_engineer == "E1":
                overlaps = task.start_tick < leave_end_tick and task.end_tick > leave_start_tick
                self.assertFalse(
                    overlaps,
                    msg=f"E1 task {task.order_id}/{task.task_name} overlaps leave Days 3-5.",
                )

    def test_a1_18_ord_105_has_five_sequential_tasks(self) -> None:
        ord_105_tasks = {
            t.task_name: t for t in self.plan.result.tasks if t.order_id == "ORD-105"
        }
        self.assertEqual(set(ord_105_tasks.keys()), set(CANONICAL_SKILLS))

        replan_start_tick = (self.disruption_ds.replan_start_day - 1) * TICKS_PER_DAY
        for i, skill in enumerate(CANONICAL_SKILLS):
            task = ord_105_tasks[skill]
            self.assertGreaterEqual(task.start_tick, replan_start_tick)
            if i > 0:
                prev_task = ord_105_tasks[CANONICAL_SKILLS[i - 1]]
                self.assertGreaterEqual(task.start_tick, prev_task.end_tick)

    def test_no_resource_overlap_after_replanning(self) -> None:
        by_engineer: dict[str, list[tuple[int, int, str, str]]] = {}
        for task in self.plan.result.tasks:
            by_engineer.setdefault(task.assigned_engineer, []).append(
                (task.start_tick, task.end_tick, task.order_id, task.task_name)
            )
        for eng_id, intervals in by_engineer.items():
            ordered = sorted(intervals, key=lambda item: (item[0], item[1]))
            for i in range(len(ordered) - 1):
                self.assertGreaterEqual(
                    ordered[i + 1][0],
                    ordered[i][1],
                    msg=f"Overlap for {eng_id}: {ordered[i]} vs {ordered[i + 1]}",
                )

    def test_comparison_does_not_falsely_label_unchanged_as_slipped(self) -> None:
        same_summary = OrderSummary("ORD-1", "Test", 1, 10, 8.0, 0.0, 0.0)
        base = ScheduleResult(
            "baseline", SolverStatus.OPTIMAL, 20, 10.0, 42, 0.1, 0, 0.0, (), (same_summary,)
        )
        disr = ScheduleResult(
            "disruption", SolverStatus.OPTIMAL, 20, 10.0, 42, 0.1, 0, 0.0, (), (same_summary,)
        )
        comps = compare_schedules(base, disr)
        self.assertEqual(len(comps), 1)
        self.assertEqual(comps[0].status, "UNCHANGED")
        self.assertEqual(comps[0].slippage_days, 0.0)

    def test_infeasible_disruption_horizon_returns_no_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            code = cli_main(
                [
                    "solve",
                    "--scenario",
                    "disruption",
                    "--orders",
                    str(ORDERS_PATH),
                    "--engineers",
                    str(ENGINEERS_PATH),
                    "--disruption",
                    str(DISRUPTION_PATH),
                    "--output-dir",
                    str(out_dir),
                    "--horizon-days",
                    "4",
                ]
            )
            self.assertEqual(code, 2)
            self.assertFalse((out_dir / "scenario2_schedule.csv").exists())
            meta = json.loads((out_dir / "scenario2_metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["status"], SolverStatus.INFEASIBLE.value)

    def test_cli_disruption_solve_validate_and_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            solve_code = cli_main(
                [
                    "solve",
                    "--scenario",
                    "disruption",
                    "--orders",
                    str(ORDERS_PATH),
                    "--engineers",
                    str(ENGINEERS_PATH),
                    "--disruption",
                    str(DISRUPTION_PATH),
                    "--output-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(solve_code, 0)

            validate_code = cli_main(
                [
                    "validate-output",
                    "--scenario",
                    "disruption",
                    "--orders",
                    str(ORDERS_PATH),
                    "--engineers",
                    str(ENGINEERS_PATH),
                    "--disruption",
                    str(DISRUPTION_PATH),
                    "--output-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(validate_code, 0)

            for filename in (
                "scenario2_schedule.csv",
                "scenario2_metadata.json",
                "scenario2_gantt.html",
                "scenario_comparison.csv",
                "management_summary.md",
            ):
                target = out_dir / filename
                self.assertTrue(target.exists(), msg=f"Missing {filename}")
                self.assertGreater(target.stat().st_size, 50)


if __name__ == "__main__":
    unittest.main()
