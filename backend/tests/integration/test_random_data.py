"""The planner must handle data it has never seen, not only the assignment orders."""

from __future__ import annotations

import random
import tempfile
import unittest
from pathlib import Path

from chiller_optimizer.export import export_schedule_csv, validate_schedule_csv
from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    Engineer,
    EngineersDataset,
    Order,
    OrdersDataset,
)
from chiller_optimizer.scheduler import SolverConfig, solve_schedule


def _random_case(seed: int, order_count: int) -> tuple[OrdersDataset, EngineersDataset]:
    rng = random.Random(seed)
    orders = tuple(
        Order(
            order_id=f"R-{i}",
            chiller_type="Random",
            capacity_tr=rng.choice([15, 120, 350, 1200, 2400]),
            priority_weight=rng.choice([1, 2, 4]),
            due_day=rng.randint(5, 15 + 3 * order_count),
            task_durations_days={s: rng.choice([0.5, 1, 2, 3.5]) for s in CANONICAL_SKILLS},
        )
        for i in range(order_count)
    )
    engineers = tuple(
        Engineer(
            engineer_id=f"P-{i}",
            name=f"Person {i}",
            primary_skills=(skill,),
            secondary_skills=tuple(s for s in rng.sample(CANONICAL_SKILLS, 1) if s != skill),
        )
        for i, skill in enumerate(CANONICAL_SKILLS)
    )
    return OrdersDataset("random", 1, orders), EngineersDataset(1.25, engineers)


class TestRandomData(unittest.TestCase):
    def test_every_random_plan_obeys_all_rules(self) -> None:
        for seed, order_count in ((1, 1), (2, 2), (3, 4), (4, 6), (5, 10)):
            with self.subTest(seed=seed, orders=order_count), tempfile.TemporaryDirectory() as tmp:
                orders, engineers = _random_case(seed, order_count)
                result = solve_schedule(orders, engineers, SolverConfig(time_limit_seconds=4))
                self.assertTrue(result.has_solution)
                path = export_schedule_csv(result, Path(tmp) / "plan.csv")
                report = validate_schedule_csv(path, orders, engineers)
                self.assertTrue(report.valid, report.errors)
                self.assertAlmostEqual(
                    report.recomputed_weighted_tardiness_days,
                    result.objective_weighted_tardiness_days,
                )


if __name__ == "__main__":
    unittest.main()
