"""ScheduleReoptimizer bridging PlanningState to the existing CP-SAT scheduler."""

from __future__ import annotations

from dataclasses import dataclass

from chiller_optimizer.disruption import (
    FreezePartition,
    OrderComparison,
    compare_schedules,
    partition_baseline_tasks,
)
from chiller_optimizer.disruption_engine.events import EventAuditEntry
from chiller_optimizer.disruption_engine.manager import EventManager
from chiller_optimizer.disruption_engine.updater import PlanningState
from chiller_optimizer.models import (
    TICKS_PER_DAY,
    DisruptionDataset,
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

        result = solve_schedule(
            state.orders_dataset,
            state.engineers_dataset,
            config,
            leave_windows=state.leave_windows,
            frozen_tasks=partition.all_frozen,
            min_unfrozen_start_tick=replan_start_tick,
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
