"""ScheduleComparator computing full before-vs-after KPIs and utilization."""

from __future__ import annotations

from dataclasses import dataclass

from chiller_optimizer.bottleneck import (
    SinglePointTask,
    compute_utilization,
    find_single_point_tasks,
)
from chiller_optimizer.disruption import OrderComparison, compare_schedules
from chiller_optimizer.disruption_engine.reoptimizer import ReoptimizationResult
from chiller_optimizer.models import CANONICAL_SKILLS, ScheduleResult


@dataclass(frozen=True)
class EngineerUtilizationRow:
    """Utilization before vs. after; each side uses its own schedule makespan."""

    engineer_id: str
    name: str
    baseline_assigned_days: float
    disruption_assigned_days: float
    baseline_available_days: float
    available_days: float
    utilization_before_pct: float
    utilization_after_pct: float


@dataclass(frozen=True)
class ComparisonReport:
    """Comprehensive before-vs-after schedule comparison report."""

    order_comparisons: tuple[OrderComparison, ...]
    weighted_tardiness_before: float
    weighted_tardiness_after: float | None
    weighted_tardiness_delta: float | None
    orders_delayed_count: int
    orders_improved_count: int
    orders_unchanged_count: int
    new_orders_count: int
    engineer_utilization: tuple[EngineerUtilizationRow, ...]
    bottleneck_skills: tuple[str, ...]
    unassigned_tasks: tuple[tuple[str, str], ...]
    infeasible_tasks: tuple[tuple[str, str], ...]
    solver_status: str
    single_point_tasks: tuple[SinglePointTask, ...] = ()


class ScheduleComparator:
    """Compares baseline and re-optimized schedules using actual solver outputs."""

    def compare(
        self,
        baseline_result: ScheduleResult,
        reopt: ReoptimizationResult,
    ) -> ComparisonReport:
        d_res = reopt.result
        state = reopt.state
        comparisons = compare_schedules(baseline_result, d_res) if d_res.has_solution else ()

        b_obj = float(baseline_result.objective_weighted_tardiness_days or 0.0)
        d_obj = (
            float(d_res.objective_weighted_tardiness_days)
            if d_res.objective_weighted_tardiness_days is not None
            else None
        )
        delta_obj = (d_obj - b_obj) if d_obj is not None else None

        delayed = sum(1 for c in comparisons if c.status == "SLIPPED")
        improved = sum(1 for c in comparisons if c.status == "IMPROVED")
        unchanged = sum(1 for c in comparisons if c.status == "UNCHANGED")
        new_count = sum(1 for c in comparisons if c.status == "NEW_ORDER")

        # Each schedule is measured over its own makespan so that the baseline
        # percentages match the ones reported for Scenario 1.
        before = {
            row.engineer_id: row
            for row in compute_utilization(baseline_result.tasks, state.engineers_dataset)
        }
        after = compute_utilization(
            (*d_res.tasks, *reopt.freeze_partition.interrupted),
            state.engineers_dataset,
            state.leave_windows,
        )
        util_rows = [
            EngineerUtilizationRow(
                engineer_id=row.engineer_id,
                name=row.name,
                baseline_assigned_days=before[row.engineer_id].assigned_days,
                disruption_assigned_days=row.assigned_days,
                baseline_available_days=before[row.engineer_id].available_days,
                available_days=row.available_days,
                utilization_before_pct=before[row.engineer_id].utilization_pct,
                utilization_after_pct=row.utilization_pct,
            )
            for row in after
        ]

        # Structural bottleneck skills: <=1 qualified engineer overall, or only one
        # engineer eligible for a specific order (e.g. thermal sizing above 200 TR).
        single_points = find_single_point_tasks(
            state.orders_dataset,
            state.engineers_dataset,
            excluded_order_ids=state.cancelled_order_ids,
        )
        single_point_skills = {p.skill for p in single_points}
        all_skills = sorted(
            {
                s
                for eng in state.engineers_dataset.engineers
                for s in eng.primary_skills + eng.secondary_skills
            }
        )
        bottlenecks = tuple(
            skill
            for skill in all_skills
            if skill in single_point_skills
            or sum(
                1
                for eng in state.engineers_dataset.engineers
                if skill in eng.primary_skills or skill in eng.secondary_skills
            )
            <= 1
        )

        # Identify unassigned tasks across active (non-cancelled) orders.
        expected_active = {
            (order.order_id, skill)
            for order in state.orders_dataset.orders
            if order.order_id not in state.cancelled_order_ids
            for skill in CANONICAL_SKILLS
        }
        assigned_keys = {(t.order_id, t.task_name) for t in d_res.tasks}
        unassigned = tuple(sorted(expected_active - assigned_keys))
        infeasible_tasks = unassigned if not d_res.has_solution else ()

        return ComparisonReport(
            order_comparisons=comparisons,
            weighted_tardiness_before=b_obj,
            weighted_tardiness_after=d_obj,
            weighted_tardiness_delta=delta_obj,
            orders_delayed_count=delayed,
            orders_improved_count=improved,
            orders_unchanged_count=unchanged,
            new_orders_count=new_count,
            engineer_utilization=tuple(util_rows),
            bottleneck_skills=bottlenecks,
            unassigned_tasks=unassigned,
            infeasible_tasks=infeasible_tasks,
            solver_status=d_res.status.value,
            single_point_tasks=single_points,
        )
