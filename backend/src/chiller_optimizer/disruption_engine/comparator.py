"""ScheduleComparator computing full before-vs-after KPIs and utilization."""

from __future__ import annotations

from dataclasses import dataclass

from chiller_optimizer.disruption import OrderComparison, compare_schedules
from chiller_optimizer.disruption_engine.reoptimizer import ReoptimizationResult
from chiller_optimizer.models import CANONICAL_SKILLS, ScheduleResult


@dataclass(frozen=True)
class EngineerUtilizationRow:
    """Utilization comparison for one engineer excluding leave windows."""

    engineer_id: str
    name: str
    baseline_assigned_days: float
    disruption_assigned_days: float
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

        # Utilization window: actual makespan of the schedule (at least 1 day).
        base_makespan = max((t.end_day for t in baseline_result.tasks), default=1.0)
        disr_makespan = max((t.end_day for t in d_res.tasks), default=base_makespan)
        horizon_window = max(base_makespan, disr_makespan, 1.0)

        base_assigned: dict[str, float] = {}
        for task in baseline_result.tasks:
            base_assigned[task.assigned_engineer] = (
                base_assigned.get(task.assigned_engineer, 0.0) + task.duration_days
            )

        disr_assigned: dict[str, float] = {}
        for task in d_res.tasks:
            disr_assigned[task.assigned_engineer] = (
                disr_assigned.get(task.assigned_engineer, 0.0) + task.duration_days
            )

        leave_days_by_eng: dict[str, float] = {}
        for lw in state.leave_windows:
            leave_days_by_eng[lw.engineer_id] = (
                leave_days_by_eng.get(lw.engineer_id, 0.0)
                + float(lw.end_day - lw.start_day + 1)
            )

        util_rows: list[EngineerUtilizationRow] = []
        for eng in state.engineers_dataset.engineers:
            b_days = base_assigned.get(eng.engineer_id, 0.0)
            d_days = disr_assigned.get(eng.engineer_id, 0.0)
            avail_days = max(0.0, horizon_window - leave_days_by_eng.get(eng.engineer_id, 0.0))
            u_before = (b_days / horizon_window) * 100.0 if horizon_window > 0 else 0.0
            u_after = (d_days / avail_days) * 100.0 if avail_days > 0 else 0.0
            util_rows.append(
                EngineerUtilizationRow(
                    engineer_id=eng.engineer_id,
                    name=eng.name,
                    baseline_assigned_days=round(b_days, 2),
                    disruption_assigned_days=round(d_days, 2),
                    available_days=round(avail_days, 2),
                    utilization_before_pct=round(u_before, 1),
                    utilization_after_pct=round(u_after, 1),
                )
            )

        # Structural bottleneck skills (<=1 qualified engineer).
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
            if sum(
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
        )
