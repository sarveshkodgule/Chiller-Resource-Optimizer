"""Disruption event handling, task freezing, replanning, and comparison."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from chiller_optimizer.models import (
    TICKS_PER_DAY,
    DisruptionDataset,
    EngineersDataset,
    LeaveWindow,
    OrdersDataset,
    ScheduledTask,
    ScheduleResult,
)
from chiller_optimizer.scheduler import SolverConfig, solve_schedule


@dataclass(frozen=True)
class FreezePartition:
    """Partition of baseline tasks at the disruption boundary."""

    frozen_completed: tuple[ScheduledTask, ...]
    frozen_in_progress: tuple[ScheduledTask, ...]
    released_in_progress: tuple[ScheduledTask, ...]

    @property
    def all_frozen(self) -> tuple[ScheduledTask, ...]:
        return self.frozen_completed + self.frozen_in_progress


@dataclass(frozen=True)
class OrderComparison:
    """Side-by-side baseline vs disruption comparison for one order."""

    order_id: str
    chiller_type: str
    priority_weight: int
    due_day: int
    baseline_completion_day: float | None
    disruption_completion_day: float
    slippage_days: float | None
    baseline_tardiness_days: float | None
    disruption_tardiness_days: float
    status: str  # "NEW_ORDER", "SLIPPED", "IMPROVED", "UNCHANGED"


@dataclass(frozen=True)
class DisruptionPlanResult:
    """Combined output from a disruption replan solve."""

    merged_orders: OrdersDataset
    freeze_partition: FreezePartition
    result: ScheduleResult
    comparisons: tuple[OrderComparison, ...]


def _task_overlaps_leave(task: ScheduledTask, leave_windows: tuple[LeaveWindow, ...]) -> bool:
    for leave in leave_windows:
        if leave.engineer_id != task.assigned_engineer:
            continue
        leave_start_tick = (leave.start_day - 1) * TICKS_PER_DAY
        leave_end_tick = leave.end_day * TICKS_PER_DAY
        if task.start_tick < leave_end_tick and task.end_tick > leave_start_tick:
            return True
    return False


def partition_baseline_tasks(
    baseline_result: ScheduleResult,
    disruption_dataset: DisruptionDataset,
) -> FreezePartition:
    """Classify baseline tasks into frozen completed, retained in-progress, or released.

    Non-preemptive policy at the disruption boundary:
    - Tasks ending at or before ``freeze_completed_through_day`` are always frozen.
    - Tasks straddling the replan start boundary are retained on their original
      engineer ONLY if that engineer has no leave overlapping the task window.
    - Otherwise, the task is released for rescheduling from the replan start onward.
    """
    freeze_end_tick = disruption_dataset.freeze_completed_through_day * TICKS_PER_DAY
    replan_start_tick = (disruption_dataset.replan_start_day - 1) * TICKS_PER_DAY

    frozen_completed: list[ScheduledTask] = []
    frozen_in_progress: list[ScheduledTask] = []
    released_in_progress: list[ScheduledTask] = []

    for task in baseline_result.tasks:
        if task.end_tick <= freeze_end_tick:
            frozen_completed.append(task)
        elif task.start_tick < replan_start_tick < task.end_tick:
            if _task_overlaps_leave(task, disruption_dataset.leave_windows):
                released_in_progress.append(task)
            else:
                frozen_in_progress.append(task)

    return FreezePartition(
        frozen_completed=tuple(frozen_completed),
        frozen_in_progress=tuple(frozen_in_progress),
        released_in_progress=tuple(released_in_progress),
    )


def merge_orders_with_disruption(
    orders_dataset: OrdersDataset,
    disruption_dataset: DisruptionDataset,
) -> OrdersDataset:
    """Combine baseline orders and newly added disruption orders."""
    existing_ids = {order.order_id for order in orders_dataset.orders}
    for added in disruption_dataset.added_orders:
        if added.order_id in existing_ids:
            raise ValueError(
                f"Disruption order '{added.order_id}' duplicates an existing order ID."
            )
        existing_ids.add(added.order_id)

    return OrdersDataset(
        scenario=disruption_dataset.scenario,
        start_day=orders_dataset.start_day,
        orders=orders_dataset.orders + disruption_dataset.added_orders,
    )


def compare_schedules(
    baseline_result: ScheduleResult,
    disruption_result: ScheduleResult,
) -> tuple[OrderComparison, ...]:
    """Compare order completion days and tardiness without false slippage labels."""
    baseline_by_id = {s.order_id: s for s in baseline_result.order_summaries}
    comparisons: list[OrderComparison] = []

    for d_sum in disruption_result.order_summaries:
        b_sum = baseline_by_id.get(d_sum.order_id)
        if b_sum is None:
            comparisons.append(
                OrderComparison(
                    order_id=d_sum.order_id,
                    chiller_type=d_sum.chiller_type,
                    priority_weight=d_sum.priority_weight,
                    due_day=d_sum.due_day,
                    baseline_completion_day=None,
                    disruption_completion_day=d_sum.completion_day,
                    slippage_days=None,
                    baseline_tardiness_days=None,
                    disruption_tardiness_days=d_sum.tardiness_days,
                    status="NEW_ORDER",
                )
            )
            continue

        slippage = d_sum.completion_day - b_sum.completion_day
        if slippage > 1e-9:
            status = "SLIPPED"
        elif slippage < -1e-9:
            status = "IMPROVED"
        else:
            status = "UNCHANGED"

        comparisons.append(
            OrderComparison(
                order_id=d_sum.order_id,
                chiller_type=d_sum.chiller_type,
                priority_weight=d_sum.priority_weight,
                due_day=d_sum.due_day,
                baseline_completion_day=b_sum.completion_day,
                disruption_completion_day=d_sum.completion_day,
                slippage_days=slippage,
                baseline_tardiness_days=b_sum.tardiness_days,
                disruption_tardiness_days=d_sum.tardiness_days,
                status=status,
            )
        )

    return tuple(comparisons)


def solve_disruption_schedule(
    baseline_result: ScheduleResult,
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    disruption_dataset: DisruptionDataset,
    config: SolverConfig | None = None,
) -> DisruptionPlanResult:
    """Freeze completed/retained work and reoptimize remaining tasks after disruption."""
    if not baseline_result.has_solution:
        raise ValueError(
            "Cannot replan from a baseline result without a valid solution "
            f"(status='{baseline_result.status.value}')."
        )

    merged_orders = merge_orders_with_disruption(orders_dataset, disruption_dataset)
    partition = partition_baseline_tasks(baseline_result, disruption_dataset)
    replan_start_tick = (disruption_dataset.replan_start_day - 1) * TICKS_PER_DAY

    disruption_result = solve_schedule(
        merged_orders,
        engineers_dataset,
        config,
        leave_windows=disruption_dataset.leave_windows,
        frozen_tasks=partition.all_frozen,
        min_unfrozen_start_tick=replan_start_tick,
    )

    comparisons = (
        compare_schedules(baseline_result, disruption_result)
        if disruption_result.has_solution
        else ()
    )

    return DisruptionPlanResult(
        merged_orders=merged_orders,
        freeze_partition=partition,
        result=disruption_result,
        comparisons=comparisons,
    )


def export_comparison_csv(
    comparisons: tuple[OrderComparison, ...],
    output_path: Path,
) -> Path:
    """Write Scenario 1 vs Scenario 2 comparison table to CSV."""
    rows = [
        {
            "Order_ID": c.order_id,
            "Chiller_Type": c.chiller_type,
            "Priority_Weight": c.priority_weight,
            "Due_Day": c.due_day,
            "Baseline_Completion_Day": c.baseline_completion_day,
            "Disruption_Completion_Day": c.disruption_completion_day,
            "Slippage_Days": c.slippage_days,
            "Baseline_Tardiness_Days": c.baseline_tardiness_days,
            "Disruption_Tardiness_Days": c.disruption_tardiness_days,
            "Status": c.status,
        }
        for c in comparisons
    ]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(output_path, index=False)
    return output_path


def export_management_summary_md(
    baseline_result: ScheduleResult,
    disruption_plan: DisruptionPlanResult,
    engineers_dataset: EngineersDataset,
    disruption_dataset: DisruptionDataset,
    output_path: Path,
) -> Path:
    """Write a data-driven Markdown management summary comparing both scenarios."""
    d_res = disruption_plan.result
    eng_names = {e.engineer_id: e.name for e in engineers_dataset.engineers}
    leave_lines = [
        f"- **{lw.engineer_id} ({eng_names.get(lw.engineer_id, lw.engineer_id)})**: "
        f"Days {lw.start_day}–{lw.end_day} ({lw.reason or 'Leave'})"
        for lw in disruption_dataset.leave_windows
    ]
    added_lines = [
        f"- **{o.order_id}** ({o.chiller_type}, weight {o.priority_weight}, due Day {o.due_day})"
        for o in disruption_dataset.added_orders
    ]

    # Dynamically identify single-point-of-failure skills from engineer dataset.
    spof_lines: list[str] = []
    all_skills = sorted(
        {s for e in engineers_dataset.engineers for s in e.primary_skills + e.secondary_skills}
    )
    for skill in all_skills:
        qualified = [
            e
            for e in engineers_dataset.engineers
            if skill in e.primary_skills or skill in e.secondary_skills
        ]
        if len(qualified) == 1:
            sole = qualified[0]
            spof_lines.append(
                f"- **{skill}**: sole qualified engineer is **{sole.engineer_id} ({sole.name})**."
            )

    table_lines = [
        "| Order | Priority | Due Day | Baseline Done | Disruption Done | Slippage | Status |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for c in disruption_plan.comparisons:
        b_done = f"{c.baseline_completion_day:g}" if c.baseline_completion_day is not None else "—"
        slip = f"{c.slippage_days:+g}d" if c.slippage_days is not None else "—"
        table_lines.append(
            f"| {c.order_id} | {c.priority_weight} | {c.due_day} | "
            f"{b_done} | {c.disruption_completion_day:g} | {slip} | {c.status} |"
        )

    b_obj = baseline_result.objective_weighted_tardiness_days or 0.0
    d_obj = d_res.objective_weighted_tardiness_days if d_res.objective_weighted_tardiness_days is not None else None
    delta_obj = f"{d_obj - b_obj:+g}d" if d_obj is not None else "N/A"
    d_obj_text = f"{d_obj:g}d" if d_obj is not None else "N/A"

    slipped_orders = [c.order_id for c in disruption_plan.comparisons if c.status == "SLIPPED"]
    slipped_text = ", ".join(slipped_orders) if slipped_orders else "None"

    lines = [
        "# Scenario 1 vs Scenario 2 — Management Summary",
        "",
        "## Disruption Events",
        f"- **Replan start:** Day {disruption_dataset.replan_start_day} "
        f"(tasks completed through Day {disruption_dataset.freeze_completed_through_day} frozen).",
        *leave_lines,
        *added_lines,
        "",
        "## Freeze Policy Applied",
        "- Non-preemptive policy: completed tasks through end of Day "
        f"{disruption_dataset.freeze_completed_through_day} are immutable "
        f"({len(disruption_plan.freeze_partition.frozen_completed)} tasks). "
        "In-progress tasks straddling the boundary are retained on their original engineer "
        f"if available ({len(disruption_plan.freeze_partition.frozen_in_progress)} tasks), "
        "or released for replanning if overlapping leave "
        f"({len(disruption_plan.freeze_partition.released_in_progress)} tasks).",
        "",
        "## Objective Summary",
        f"- **Baseline (`{baseline_result.status.value}`):** Weighted tardiness = **{b_obj:g} days**.",
        f"- **Disruption (`{d_res.status.value}`):** Weighted tardiness = **{d_obj_text}** "
        f"(change: **{delta_obj}**).",
        f"- **Slipped orders:** {slipped_text}",
        "",
        "## Order-by-Order Comparison",
        *table_lines,
        "",
        "## Structural Single Points of Failure",
        *(spof_lines if spof_lines else ["- None detected in engineer skill matrix."]),
        "",
        "## Mitigation Recommendations",
        "1. **Cross-training:** Remove single points of failure identified above so leave or "
        "rush orders do not stall entire queues.",
        "2. **Selective overtime:** Apply targeted overtime on the tightest critical-path tasks "
        "to pull back slipped high-priority orders.",
        "3. **Subcontracting:** Temporarily outsource overload tasks for high-capacity or "
        "specialized skills during leave windows.",
        "",
    ]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines), encoding="utf-8")
    return output_path
