"""ScheduleReoptimizer bridging PlanningState to the existing CP-SAT scheduler."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from chiller_optimizer.disruption import (
    FreezePartition,
    OrderComparison,
    compare_schedules,
    credited_progress_ticks,
    partition_baseline_tasks,
)
from chiller_optimizer.disruption_engine.events import EventAuditEntry, EventValidationError
from chiller_optimizer.disruption_engine.manager import EventManager
from chiller_optimizer.disruption_engine.updater import PlanningState
from chiller_optimizer.duration import calculate_task_duration_ticks
from chiller_optimizer.models import (
    TICKS_PER_DAY,
    DisruptionDataset,
    ScheduledTask,
    ScheduleResult,
)
from chiller_optimizer.scheduler import SolverConfig, solve_schedule


@dataclass(frozen=True)
class ReoptimizationResult:
    """Complete output of an event-driven disruption re-optimization run."""

    scenario_id: str
    state: PlanningState
    freeze_partition: FreezePartition
    result: ScheduleResult
    comparisons: tuple[OrderComparison, ...]
    audit_history: tuple[EventAuditEntry, ...]


def _full_duration(task: ScheduledTask, state: PlanningState) -> int:
    """Normal duration of the task for the engineer it is assigned to."""
    order = next(o for o in state.orders_dataset.orders if o.order_id == task.order_id)
    return calculate_task_duration_ticks(
        order.task_durations_days[task.task_name],
        is_secondary_skill=task.is_secondary_skill,
        secondary_multiplier=state.engineers_dataset.secondary_skill_multiplier,
    )


def _shorter_duration(task: ScheduledTask, state: PlanningState) -> int:
    """Duration of an open step that is expected to finish early."""
    key = (task.order_id, task.task_name)
    if key not in state.new_early_keys:
        return task.duration_ticks  # An earlier replan already shortened it.
    end = (state.early_completed_end_ticks or {})[key]
    if end <= task.start_tick:
        raise EventValidationError(
            f"'{task.task_name}' of {task.order_id} has not started yet, so it cannot be "
            f"finished by Day {end / TICKS_PER_DAY:g}."
        )
    return min(end, task.end_tick) - task.start_tick


def _apply_events_to_started_task(
    task: ScheduledTask, state: PlanningState, replan_start_tick: int
) -> ScheduledTask:
    """Update a started task for events that affect it, such as a longer duration."""
    if task.start_tick >= replan_start_tick:
        return task
    key = (task.order_id, task.task_name)
    if task.end_tick <= replan_start_tick:
        if key in state.changed_duration_keys:
            raise EventValidationError(
                f"'{task.task_name}' of {task.order_id} finished on Day "
                f"{math.ceil(task.end_day)}, so its duration can no longer change. "
                "Add rework instead."
            )
        return task

    end = task.end_tick
    early_end = (
        (state.early_completed_end_ticks or {}).get(key) if key in state.new_early_keys else None
    )
    if task.order_id in state.cancelled_order_ids:
        end = replan_start_tick  # Work on a cancelled order stops now.
    elif early_end is not None:
        end = max(task.start_tick + 1, min(early_end, end))
    else:
        if key in state.changed_duration_keys:
            end = task.start_tick + _full_duration(task, state)
        end = max(replan_start_tick, end + (state.new_rework_ticks or {}).get(key, 0))
    return replace(task, end_tick=end, duration_ticks=end - task.start_tick)


class ScheduleReoptimizer:
    """Freezes historical completed work and re-optimizes via ``solve_schedule``."""

    def reoptimize(
        self,
        baseline_result: ScheduleResult,
        state: PlanningState,
        config: SolverConfig | None = None,
        *,
        event_manager: EventManager | None = None,
    ) -> ReoptimizationResult:
        """Re-optimize remaining work from ``state.cutoff_day`` onward."""
        if not baseline_result.has_solution:
            raise ValueError(
                "Cannot re-optimize from a baseline result without a valid solution "
                f"(status='{baseline_result.status.value}')."
            )

        boundary_ds = DisruptionDataset(
            scenario=state.scenario_id,
            replan_start_day=state.cutoff_day,
            freeze_completed_through_day=state.freeze_completed_through_day,
            leave_windows=state.leave_windows,
            added_orders=(),
        )
        replan_start_tick = (state.cutoff_day - 1) * TICKS_PER_DAY
        current_plan = replace(
            baseline_result,
            tasks=tuple(
                _apply_events_to_started_task(task, state, replan_start_tick)
                for task in baseline_result.tasks
            ),
        )
        partition = partition_baseline_tasks(current_plan, boundary_ds)

        frozen_list: list[ScheduledTask] = list(partition.all_frozen)
        frozen_keys = {(t.order_id, t.task_name) for t in frozen_list}
        extra_work = {
            key: ticks
            for key, ticks in (state.rework_duration_ticks or {}).items()
            if key not in frozen_keys
        }
        # A later step expected to finish early is planned with that shorter duration.
        for task in current_plan.tasks:
            key = (task.order_id, task.task_name)
            if key in (state.early_completed_end_ticks or {}) and task.start_tick >= replan_start_tick:
                extra_work[key] = _shorter_duration(task, state) - _full_duration(task, state)

        # Rework on a finished step becomes a new task; rework planned earlier but not
        # done yet is planned again.
        completed = {(t.order_id, t.task_name) for t in partition.frozen_completed}
        frozen_rework = {
            key: ticks for key, ticks in (state.new_rework_ticks or {}).items() if key in completed
        }
        for task in current_plan.tasks:
            skill = task.task_name.split(" (rework")[0]
            key = (task.order_id, skill)
            if (
                skill != task.task_name
                and key in frozen_keys
                and (task.order_id, task.task_name) not in frozen_keys
            ):
                frozen_rework[key] = frozen_rework.get(key, 0) + task.duration_ticks

        result = solve_schedule(
            state.orders_dataset,
            state.engineers_dataset,
            config,
            leave_windows=state.leave_windows,
            frozen_tasks=tuple(frozen_list),
            min_unfrozen_start_tick=replan_start_tick,
            task_earliest_start_ticks=state.task_earliest_start_ticks,
            cancelled_order_ids=state.cancelled_order_ids,
            rework_duration_ticks=extra_work,
            frozen_rework_ticks=frozen_rework,
            skill_blackout_windows=state.skill_blackout_windows,
            skill_effective_start_ticks=state.skill_effective_start_ticks,
            engineer_earliest_start_ticks=state.engineer_earliest_start_ticks,
            engineer_latest_end_ticks=state.engineer_latest_end_ticks,
            overtime_windows=tuple(
                (
                    ot.engineer_id,
                    (ot.start_day - 1) * TICKS_PER_DAY,
                    ot.end_day * TICKS_PER_DAY,
                    ot.extra_capacity_days,
                )
                for ot in state.approved_overtime
            ),
            credited_ticks=(
                credited_progress_ticks(partition)
                if state.resume_interrupted
                else None
            ),
        )

        comparisons = (
            compare_schedules(baseline_result, result)
            if result.has_solution
            else ()
        )

        return ReoptimizationResult(
            scenario_id=state.scenario_id,
            state=state,
            freeze_partition=partition,
            result=result,
            comparisons=comparisons,
            audit_history=event_manager.history if event_manager is not None else (),
        )
