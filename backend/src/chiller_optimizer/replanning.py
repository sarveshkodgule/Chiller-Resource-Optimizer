"""One replan step: apply events to a base plan and re-optimize the open work.

The base plan is either a fresh Day 1 plan or the plan a manager approved. When
an approved plan is repaired again, the events behind it are applied first, so a
second disruption keeps the leave, orders, and finished work of the first one.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from chiller_optimizer.disruption_engine import (
    SUPPORTED_EVENT_TYPES,
    EventAuditEntry,
    EventManager,
    EventValidationError,
    EventValidator,
    PlanningDataUpdater,
    ScheduleReoptimizer,
)
from chiller_optimizer.disruption_engine.reoptimizer import ReoptimizationResult
from chiller_optimizer.disruption_engine.updater import PlanningState
from chiller_optimizer.duration import coordinate_to_ticks
from chiller_optimizer.models import (
    EngineersDataset,
    OrdersDataset,
    OrderSummary,
    ScheduledTask,
    ScheduleResult,
    SolverStatus,
)
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule

CARRIED_PREFIX = "EARLIER-"


@dataclass(frozen=True)
class BasePlan:
    """The plan to repair, plus the events that led to it."""

    result: ScheduleResult
    events: tuple[dict[str, Any], ...] = ()
    earliest_cutoff_day: int = 1


def fresh_base(
    orders: OrdersDataset, engineers: EngineersDataset, config: SolverConfig
) -> BasePlan:
    return BasePlan(solve_baseline_schedule(orders, engineers, config))


def base_from_approved(plan: dict[str, Any]) -> BasePlan:
    """Rebuild the base plan from a stored, approved schedule."""
    tasks = tuple(
        ScheduledTask(
            order_id=t["order_id"],
            task_name=t["task_name"],
            assigned_engineer=t["assigned_engineer"],
            start_tick=coordinate_to_ticks(t["start_day"]),
            end_tick=coordinate_to_ticks(t["end_day"]),
            duration_ticks=coordinate_to_ticks(t["duration_days"]),
            is_secondary_skill=t["is_secondary_skill"],
        )
        for t in plan["tasks"]
    )
    score = float(plan["objective_weighted_tardiness_days"] or 0.0)
    result = ScheduleResult(
        scenario=plan["scenario_id"],
        status=SolverStatus(plan["status"]),
        horizon_days=plan["horizon_days"],
        time_limit_seconds=0.0,
        random_seed=0,
        wall_time_seconds=0.0,
        objective_weighted_tardiness_ticks=coordinate_to_ticks(score),
        objective_weighted_tardiness_days=score,
        tasks=tasks,
        order_summaries=tuple(OrderSummary(**s) for s in plan["order_summaries"]),
    )
    return BasePlan(result, tuple(plan["event_history"]), plan["cutoff_day"] or 1)


def build_state(
    orders: OrdersDataset,
    engineers: EngineersDataset,
    base: BasePlan,
    *,
    scenario_id: str,
    cutoff_day: int,
    events: list[dict[str, Any]],
    description: str = "",
    event_manager: EventManager | None = None,
) -> PlanningState:
    """Validate the events and apply them after the ones already in the base plan."""
    if cutoff_day < base.earliest_cutoff_day:
        raise EventValidationError(
            f"The approved plan already starts from Day {base.earliest_cutoff_day}. "
            "Choose that day or a later one."
        )
    carried = [
        {**event, "event_id": f"{CARRIED_PREFIX}{i + 1}"} for i, event in enumerate(base.events)
    ]
    batch = EventValidator(
        existing_order_ids={o.order_id for o in orders.orders},
        valid_engineer_ids={e.engineer_id for e in engineers.engineers},
        supported_event_types=SUPPORTED_EVENT_TYPES,
    ).validate_batch_dict(
        {
            "scenario_id": scenario_id,
            "cutoff_day": cutoff_day,
            "description": description,
            "events": [*carried, *events],
        },
        source_name="request",
    )
    return PlanningDataUpdater().apply_batch(
        orders,
        engineers,
        batch,
        event_manager=event_manager,
        carried_event_count=len(carried),
    )


def replan(
    orders: OrdersDataset,
    engineers: EngineersDataset,
    base: BasePlan,
    config: SolverConfig,
    *,
    scenario_id: str,
    cutoff_day: int,
    events: list[dict[str, Any]],
    description: str = "",
    resume_interrupted: bool = False,
) -> tuple[ReoptimizationResult, tuple[EventAuditEntry, ...]]:
    """Return the repaired plan and the audit entries of the new events."""
    manager = EventManager()
    state = build_state(
        orders,
        engineers,
        base,
        scenario_id=scenario_id,
        cutoff_day=cutoff_day,
        events=events,
        description=description,
        event_manager=manager,
    )
    reopt = ScheduleReoptimizer().reoptimize(
        base.result,
        replace(state, resume_interrupted=resume_interrupted),
        config,
        event_manager=manager,
    )
    audit = tuple(e for e in manager.history if not e.event_id.startswith(CARRIED_PREFIX))
    return reopt, audit
