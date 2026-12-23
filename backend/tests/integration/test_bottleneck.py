"""Tests for the idle-gap tie-breaker, bottleneck analysis, mitigations, and PNG export."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from chiller_optimizer.bottleneck import (
    compute_utilization,
    find_single_point_tasks,
    primary_bottlenecks,
    rank_bottlenecks,
)
from chiller_optimizer.data_loader import load_disruption, load_engineers, load_orders
from chiller_optimizer.disruption import credited_progress_ticks, solve_disruption_schedule
from chiller_optimizer.export import export_schedule_csv, validate_schedule_csv
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule
from chiller_optimizer.visualization import export_gantt_png

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


class TestBottleneckAnalysis(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.orders = load_orders(DATA_DIR / "orders.json")
        cls.engineers = load_engineers(DATA_DIR / "engineers.json")
        cls.disruption = load_disruption(DATA_DIR / "scenario2_disruption.json")
        cls.baseline = solve_baseline_schedule(cls.orders, cls.engineers)
        cls.plan = solve_disruption_schedule(
            cls.baseline, cls.orders, cls.engineers, cls.disruption
        )

    def test_gap_removal_keeps_objective_and_never_finishes_later(self) -> None:
        loose = solve_baseline_schedule(
            self.orders, self.engineers, SolverConfig(remove_idle_gaps=False)
        )
        self.assertEqual(
            self.baseline.objective_weighted_tardiness_ticks,
            loose.objective_weighted_tardiness_ticks,
        )
        self.assertLessEqual(
            sum(t.end_tick for t in self.baseline.tasks), sum(t.end_tick for t in loose.tasks)
        )

    def test_scenario_objectives(self) -> None:
        self.assertEqual(self.baseline.objective_weighted_tardiness_days, 12.5)
        self.assertEqual(self.plan.result.objective_weighted_tardiness_days, 28.0)

    def test_resume_option_credits_only_finished_work(self) -> None:
        resumed = solve_disruption_schedule(
            self.baseline, self.orders, self.engineers, self.disruption, resume_interrupted=True
        )
        self.assertEqual(resumed.result.objective_weighted_tardiness_days, 23.0)

        def thermal_103(plan):
            return next(
                t
                for t in plan.result.tasks
                if (t.order_id, t.task_name) == ("ORD-103", "Thermal Sizing")
            )

        self.assertEqual(thermal_103(self.plan).duration_days, 3.0)
        self.assertEqual(thermal_103(resumed).duration_days, 2.0)

        credit = credited_progress_ticks(resumed.freeze_partition, 4)
        self.assertEqual(credit, {("ORD-103", "Thermal Sizing", "E1"): 2})
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = export_schedule_csv(resumed.result, Path(tmp) / "resume.csv")
            common = {
                "leave_windows": self.disruption.leave_windows,
                "frozen_tasks": resumed.freeze_partition.all_frozen,
            }
            args = (csv_path, resumed.merged_orders, self.engineers)
            self.assertTrue(validate_schedule_csv(*args, **common, credited_ticks=credit).valid)
            self.assertFalse(validate_schedule_csv(*args, **common).valid)

    def test_scenario2_primary_bottleneck_is_thermal_engineer(self) -> None:
        cfg = SolverConfig(remove_idle_gaps=False)
        ranking = rank_bottlenecks(
            self.engineers,
            self.plan.result.objective_weighted_tardiness_days,
            lambda team: solve_disruption_schedule(
                self.baseline, self.orders, team, self.disruption, cfg
            ).result,
        )
        top = primary_bottlenecks(ranking)
        self.assertEqual([r.engineer_id for r in top], ["E1"])
        self.assertEqual(top[0].improvement_days, 9.0)

    def test_no_primary_bottleneck_when_nothing_is_late(self) -> None:
        relaxed = replace(
            self.orders, orders=tuple(replace(o, due_day=60) for o in self.orders.orders)
        )
        ranking = rank_bottlenecks(
            self.engineers, 0.0, lambda team: solve_baseline_schedule(relaxed, team)
        )
        self.assertEqual(primary_bottlenecks(ranking), ())

    def test_single_points_respect_capacity_limit(self) -> None:
        points = find_single_point_tasks(self.orders, self.engineers)
        thermal = [(p.order_id, p.only_engineer_id) for p in points if p.skill == "Thermal Sizing"]
        self.assertEqual(thermal, [("ORD-103", "E1")])

    def test_utilization_excludes_leave(self) -> None:
        rows = compute_utilization(
            self.plan.result.tasks, self.engineers, self.disruption.leave_windows
        )
        anil = next(r for r in rows if r.engineer_id == "E1")
        makespan = max(t.end_day for t in self.plan.result.tasks)
        self.assertEqual(anil.available_days, makespan - 3)

    def test_png_gantt_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = export_gantt_png(
                self.plan.result,
                self.plan.merged_orders,
                self.engineers,
                Path(tmp) / "gantt.png",
                title="Test",
                leave_windows=self.disruption.leave_windows,
                replan_boundary_day=2.0,
            )
            self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")


if __name__ == "__main__":
    unittest.main()
