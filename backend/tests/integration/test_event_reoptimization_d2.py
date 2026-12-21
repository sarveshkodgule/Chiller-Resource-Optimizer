"""Phase D2 integration tests for event-driven leave, new order, and Scenario 2."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from chiller_optimizer.cli import main as cli_main
from chiller_optimizer.data_loader import load_disruption, load_engineers, load_orders
from chiller_optimizer.disruption import solve_disruption_schedule
from chiller_optimizer.disruption_engine import (
    D2_SUPPORTED_EVENT_TYPES,
    EventManager,
    EventValidationError,
    EventValidator,
    PlanningDataUpdater,
    ScheduleReoptimizer,
    load_event_batch,
)
from chiller_optimizer.eligibility import evaluate_eligibility
from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    TICKS_PER_DAY,
    ScheduleResult,
    SolverStatus,
)
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"
DISRUPTION_PATH = DATA_DIR / "scenario2_disruption.json"
EVENTS_S2_PATH = DATA_DIR / "events_scenario2.json"


class TestEventReoptimizationPhaseD2(unittest.TestCase):
    """Covers D01, D02, D05, D26-D31, D34, and exact Scenario 2 equivalence."""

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
            supported_event_types=D2_SUPPORTED_EVENT_TYPES,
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

    def test_scenario2_event_batch_matches_legacy_disruption(self) -> None:
        batch = load_event_batch(
            EVENTS_S2_PATH,
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
            supported_event_types=D2_SUPPORTED_EVENT_TYPES,
        )
        manager = EventManager()
        state = PlanningDataUpdater().apply_batch(
            self.orders_ds, self.engineers_ds, batch, event_manager=manager
        )
        reopt = ScheduleReoptimizer().reoptimize(
            self.baseline, state, self.cfg, event_manager=manager
        )

        disruption_ds = load_disruption(
            DISRUPTION_PATH,
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
        )
        legacy = solve_disruption_schedule(
            self.baseline, self.orders_ds, self.engineers_ds, disruption_ds, self.cfg
        )

        self.assertEqual(reopt.result.status, legacy.result.status)
        self.assertEqual(
            reopt.result.objective_weighted_tardiness_ticks,
            legacy.result.objective_weighted_tardiness_ticks,
        )
        self.assertEqual(reopt.result.tasks, legacy.result.tasks)
        self.assertEqual(len(manager.history), 2)
        self.assertTrue(all(e.status == "APPLIED" for e in manager.history))

    def test_d01_single_engineer_leave(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d01_leave",
                "cutoff_day": 3,
                "events": [
                    {"event_type": "ENGINEER_LEAVE", "engineer_id": "E1", "start_day": 3, "end_day": 5}
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        for task in reopt.result.tasks:
            if task.assigned_engineer == "E1":
                self.assertFalse(task.start_tick < 5 * TICKS_PER_DAY and task.end_tick > 2 * TICKS_PER_DAY)

    def test_d02_multiple_engineer_leave(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d02_multi_leave",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "MULTIPLE_ENGINEER_LEAVE",
                        "engineer_ids": ["E1", "E5"],
                        "start_day": 4,
                        "end_day": 5,
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)
        for task in reopt.result.tasks:
            if task.assigned_engineer in ("E1", "E5"):
                self.assertFalse(task.start_tick < 5 * TICKS_PER_DAY and task.end_tick > 3 * TICKS_PER_DAY)

    def test_d05_d26_d27_d28_d29_new_order_and_hard_constraints(self) -> None:
        _, reopt = self._run_batch(
            {
                "scenario_id": "d05_new_order",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "NEW_ORDER",
                        "order_id": "ORD-201",
                        "chiller_type": "90 TR Process",
                        "capacity_tr": 90,
                        "priority_weight": 4,
                        "due_day": 12,
                        "task_durations": {
                            "Thermal Sizing": 1,
                            "3D CAD Modeling": 1.5,
                            "Sheet Metal & Piping": 1,
                            "Electrical & PLC": 1,
                            "2D Manufacturing Drawings": 1,
                        },
                    }
                ],
            }
        )
        self.assertTrue(reopt.result.has_solution)

        # D26: frozen completed work unchanged
        task_map = {(t.order_id, t.task_name): t for t in reopt.result.tasks}
        for frozen in reopt.freeze_partition.all_frozen:
            actual = task_map[(frozen.order_id, frozen.task_name)]
            self.assertEqual(actual, frozen)

        # D27: no engineer overlaps
        by_eng: dict[str, list[tuple[int, int]]] = {}
        for t in reopt.result.tasks:
            by_eng.setdefault(t.assigned_engineer, []).append((t.start_tick, t.end_tick))
        for intervals in by_eng.values():
            ordered = sorted(intervals)
            for i in range(len(ordered) - 1):
                self.assertGreaterEqual(ordered[i + 1][0], ordered[i][1])

        # D28: no ineligible assignment
        orders_by_id = {o.order_id: o for o in reopt.state.orders_dataset.orders}
        eng_by_id = {e.engineer_id: e for e in reopt.state.engineers_dataset.engineers}
        for t in reopt.result.tasks:
            decision = evaluate_eligibility(
                orders_by_id[t.order_id],
                t.task_name,
                eng_by_id[t.assigned_engineer],
                secondary_multiplier=reopt.state.engineers_dataset.secondary_skill_multiplier,
            )
            self.assertTrue(decision.eligible)

        # D29: sequential dependencies valid for every order including ORD-201
        for order in reopt.state.orders_dataset.orders:
            for i in range(len(CANONICAL_SKILLS) - 1):
                prev_t = task_map[(order.order_id, CANONICAL_SKILLS[i])]
                next_t = task_map[(order.order_id, CANONICAL_SKILLS[i + 1])]
                self.assertGreaterEqual(next_t.start_tick, prev_t.end_tick)

    def test_d30_infeasible_disruption_returns_no_csv(self) -> None:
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
                    "--horizon-days",
                    "4",
                ]
            )
            self.assertEqual(code, 2)
            self.assertFalse((out_dir / "scenario2_original_schedule.csv").exists())
            meta = json.loads((out_dir / "scenario2_original_metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["status"], SolverStatus.INFEASIBLE.value)

    def test_d31_unknown_status_never_fabricates_schedule(self) -> None:
        unknown_result = ScheduleResult(
            scenario="scenario2_original",
            status=SolverStatus.UNKNOWN,
            horizon_days=40,
            time_limit_seconds=1.0,
            random_seed=42,
            wall_time_seconds=1.0,
            objective_weighted_tardiness_ticks=None,
            objective_weighted_tardiness_days=None,
            tasks=(),
            order_summaries=(),
            message="Time limit reached before finding a solution.",
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            with patch("chiller_optimizer.disruption_engine.reoptimizer.solve_schedule", return_value=unknown_result):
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
            self.assertEqual(code, 2)
            self.assertFalse((out_dir / "scenario2_original_schedule.csv").exists())
            meta = json.loads((out_dir / "scenario2_original_metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["status"], SolverStatus.UNKNOWN.value)

    def test_d34_reproducible_results(self) -> None:
        raw = {
            "scenario_id": "d34_repro",
            "cutoff_day": 3,
            "events": [
                {"event_type": "ENGINEER_LEAVE", "engineer_id": "E1", "start_day": 3, "end_day": 5}
            ],
        }
        _, r1 = self._run_batch(raw)
        _, r2 = self._run_batch(raw)
        self.assertEqual(
            r1.result.objective_weighted_tardiness_ticks,
            r2.result.objective_weighted_tardiness_ticks,
        )
        self.assertEqual(r1.result.tasks, r2.result.tasks)

    def test_unsupported_event_rejected_by_d2_updater(self) -> None:
        batch = EventValidator(
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
        ).validate_batch_dict(
            {
                "scenario_id": "unsupported",
                "cutoff_day": 3,
                "events": [
                    {
                        "event_type": "OVERTIME_APPROVED",
                        "engineer_id": "E2",
                        "start_day": 3,
                        "end_day": 5,
                        "extra_capacity_days": 0.5,
                    }
                ],
            }
        )
        manager = EventManager()
        with self.assertRaisesRegex(EventValidationError, "not yet supported by PlanningDataUpdater"):
            PlanningDataUpdater(supported_event_types=D2_SUPPORTED_EVENT_TYPES).apply_batch(
                self.orders_ds, self.engineers_ds, batch, event_manager=manager
            )
        self.assertEqual(len(manager.history), 1)
        self.assertEqual(manager.history[0].status, "REJECTED")

    def test_cli_disrupt_end_to_end_outputs(self) -> None:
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
            for name in (
                "scenario2_original_schedule.csv",
                "scenario2_original_metadata.json",
                "scenario2_original_comparison.csv",
                "scenario2_original_audit.json",
                "scenario2_original_gantt.html",
            ):
                p = out_dir / name
                self.assertTrue(p.exists(), msg=f"Missing {name}")
                self.assertGreater(p.stat().st_size, 50)


if __name__ == "__main__":
    unittest.main()
