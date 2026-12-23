"""ScheduleReoptimizer bridging PlanningState to the existing CP-SAT scheduler."""

from __future__ import annotations

from dataclasses import dataclass, replace

from chiller_optimizer.disruption import (
    FreezePartition,
    OrderComparison,
    compare_schedules,
    credited_progress_ticks,
    partition_baseline_tasks,
)
from chiller_optimizer.disruption_engine.events import EventAuditEntry
from chiller_optimizer.disruption_engine.manager import EventManager
from chiller_optimizer.disruption_engine.updater import PlanningState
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
        partition = partition_baseline_tasks(baseline_result, boundary_ds)
        replan_start_tick = (state.cutoff_day - 1) * TICKS_PER_DAY

        # Apply any TASK_COMPLETED_EARLY overrides by pinning a shorter frozen interval.
        frozen_list: list[ScheduledTask] = list(partition.all_frozen)
        frozen_keys = {(t.order_id, t.task_name) for t in frozen_list}
        baseline_task_map = {(t.order_id, t.task_name): t for t in baseline_result.tasks}

        for key, end_tick in (state.early_completed_end_ticks or {}).items():
            if key in frozen_keys:
                continue
            base_task = baseline_task_map.get(key)
            if base_task is None:
                continue
            actual_end = max(base_task.start_tick + 1, min(end_tick, base_task.end_tick))
            actual_dur = actual_end - base_task.start_tick
            frozen_list.append(
                replace(base_task, end_tick=actual_end, duration_ticks=actual_dur)
            )
            frozen_keys.add(key)

        overtime_extra_by_eng: dict[str, float] = {}
        for ot in state.approved_overtime:
            overtime_extra_by_eng[ot.engineer_id] = (
                overtime_extra_by_eng.get(ot.engineer_id, 0.0) + ot.extra_capacity_days
            )

        result = solve_schedule(
            state.orders_dataset,
            state.engineers_dataset,
            config,
            leave_windows=state.leave_windows,
            frozen_tasks=tuple(frozen_list),
            min_unfrozen_start_tick=replan_start_tick,
            task_earliest_start_ticks=state.task_earliest_start_ticks,
            cancelled_order_ids=state.cancelled_order_ids,
            rework_duration_ticks=state.rework_duration_ticks,
            skill_blackout_windows=state.skill_blackout_windows,
            skill_effective_start_ticks=state.skill_effective_start_ticks,
            engineer_earliest_start_ticks=state.engineer_earliest_start_ticks,
            engineer_latest_end_ticks=state.engineer_latest_end_ticks,
            overtime_extra_by_engineer=overtime_extra_by_eng,
            credited_ticks=(
                credited_progress_ticks(partition, replan_start_tick)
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
