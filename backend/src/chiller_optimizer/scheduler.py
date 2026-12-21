"""Google OR-Tools CP-SAT scheduler for Scenario 1 resource allocation.

Time representation (half-open intervals ``[start_tick, end_tick)``):
- ``TICKS_PER_DAY = 2`` (each tick = 0.5 working day).
- Tick 0 = 0.0 elapsed working days (start of Day 1).
- Tick 2 = 1.0 elapsed working days (end of Day 1 / start of Day 2).
- Tick ``2 * d`` = ``d.0`` elapsed working days (end of Day ``d``).
- ``tardiness_ticks[o] = max(0, completion_tick[o] - 2 * due_day[o])``.

Objective:
    Minimize ``sum(priority_weight[o] * tardiness_ticks[o])``
which is exactly ``2 * sum(priority_weight[o] * tardiness_days[o])``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ortools.sat.python import cp_model

from chiller_optimizer.duration import TICKS_PER_DAY
from chiller_optimizer.eligibility import get_eligible_engineers
from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    EngineersDataset,
    OrdersDataset,
    OrderSummary,
    ScheduledTask,
    ScheduleResult,
    SolverStatus,
)

logger = logging.getLogger("chiller_optimizer.scheduler")

DEFAULT_HORIZON_DAYS: int = 40
DEFAULT_TIME_LIMIT_SECONDS: float = 30.0
DEFAULT_RANDOM_SEED: int = 42


@dataclass(frozen=True)
class SolverConfig:
    """Configuration options for the CP-SAT solver."""

    horizon_days: int = DEFAULT_HORIZON_DAYS
    time_limit_seconds: float = DEFAULT_TIME_LIMIT_SECONDS
    random_seed: int = DEFAULT_RANDOM_SEED
    num_search_workers: int = 1


def _map_solver_status(status_code: int) -> SolverStatus:
    mapping = {
        cp_model.OPTIMAL: SolverStatus.OPTIMAL,
        cp_model.FEASIBLE: SolverStatus.FEASIBLE,
        cp_model.INFEASIBLE: SolverStatus.INFEASIBLE,
        cp_model.MODEL_INVALID: SolverStatus.MODEL_INVALID,
        cp_model.UNKNOWN: SolverStatus.UNKNOWN,
    }
    return mapping.get(status_code, SolverStatus.UNKNOWN)


def solve_baseline_schedule(
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    config: SolverConfig | None = None,
) -> ScheduleResult:
    """Build and solve the Scenario 1 CP-SAT scheduling model."""
    cfg = config or SolverConfig()
    if cfg.horizon_days <= 0:
        raise ValueError(f"horizon_days must be > 0, got {cfg.horizon_days}.")
    if cfg.time_limit_seconds <= 0:
        raise ValueError(f"time_limit_seconds must be > 0, got {cfg.time_limit_seconds}.")

    horizon_ticks = cfg.horizon_days * TICKS_PER_DAY
    model = cp_model.CpModel()

    task_start: dict[tuple[str, str], cp_model.IntVar] = {}
    task_end: dict[tuple[str, str], cp_model.IntVar] = {}
    engineer_intervals: dict[str, list[cp_model.IntervalVar]] = {
        eng.engineer_id: [] for eng in engineers_dataset.engineers
    }
    assignment_vars: dict[tuple[str, str, str], tuple[cp_model.IntVar, int, bool]] = {}

    for order in orders_dataset.orders:
        prev_end: cp_model.IntVar | None = None
        for skill in CANONICAL_SKILLS:
            key = (order.order_id, skill)
            eligible_decisions = get_eligible_engineers(order, skill, engineers_dataset)
            if not eligible_decisions:
                return ScheduleResult(
                    scenario=orders_dataset.scenario,
                    status=SolverStatus.INFEASIBLE,
                    horizon_days=cfg.horizon_days,
                    time_limit_seconds=cfg.time_limit_seconds,
                    random_seed=cfg.random_seed,
                    wall_time_seconds=0.0,
                    objective_weighted_tardiness_ticks=None,
                    objective_weighted_tardiness_days=None,
                    tasks=(),
                    order_summaries=(),
                    message=(
                        f"No eligible engineer for order '{order.order_id}' task '{skill}'."
                    ),
                )

            start_var = model.NewIntVar(0, horizon_ticks, f"start_{order.order_id}_{skill}")
            end_var = model.NewIntVar(0, horizon_ticks, f"end_{order.order_id}_{skill}")
            task_start[key] = start_var
            task_end[key] = end_var

            if prev_end is not None:
                model.Add(start_var >= prev_end)
            prev_end = end_var

            option_bools: list[cp_model.IntVar] = []
            for decision in eligible_decisions:
                assert decision.duration_ticks is not None
                dur_ticks = decision.duration_ticks
                if dur_ticks > horizon_ticks:
                    continue

                assign_bool = model.NewBoolVar(
                    f"assign_{order.order_id}_{skill}_{decision.engineer_id}"
                )
                opt_start = model.NewIntVar(
                    0, horizon_ticks - dur_ticks, f"opt_s_{order.order_id}_{skill}_{decision.engineer_id}"
                )
                opt_end = model.NewIntVar(
                    dur_ticks, horizon_ticks, f"opt_e_{order.order_id}_{skill}_{decision.engineer_id}"
                )
                opt_interval = model.NewOptionalIntervalVar(
                    opt_start,
                    dur_ticks,
                    opt_end,
                    assign_bool,
                    f"int_{order.order_id}_{skill}_{decision.engineer_id}",
                )

                model.Add(start_var == opt_start).OnlyEnforceIf(assign_bool)
                model.Add(end_var == opt_end).OnlyEnforceIf(assign_bool)

                engineer_intervals[decision.engineer_id].append(opt_interval)
                option_bools.append(assign_bool)
                assignment_vars[(order.order_id, skill, decision.engineer_id)] = (
                    assign_bool,
                    dur_ticks,
                    decision.is_secondary_skill,
                )

            if not option_bools:
                return ScheduleResult(
                    scenario=orders_dataset.scenario,
                    status=SolverStatus.INFEASIBLE,
                    horizon_days=cfg.horizon_days,
                    time_limit_seconds=cfg.time_limit_seconds,
                    random_seed=cfg.random_seed,
                    wall_time_seconds=0.0,
                    objective_weighted_tardiness_ticks=None,
                    objective_weighted_tardiness_days=None,
                    tasks=(),
                    order_summaries=(),
                    message=(
                        f"Horizon of {cfg.horizon_days} days is too short for "
                        f"order '{order.order_id}' task '{skill}'."
                    ),
                )

            model.AddExactlyOne(option_bools)

    for engineer_id, intervals in engineer_intervals.items():
        if len(intervals) > 1:
            model.AddNoOverlap(intervals)

    final_skill = CANONICAL_SKILLS[-1]
    tardiness_vars: dict[str, cp_model.IntVar] = {}
    weighted_terms: list[cp_model.LinearExpr] = []

    for order in orders_dataset.orders:
        completion_var = task_end[(order.order_id, final_skill)]
        due_tick = order.due_day * TICKS_PER_DAY
        tardiness_var = model.NewIntVar(0, horizon_ticks, f"tardiness_{order.order_id}")
        model.Add(tardiness_var >= completion_var - due_tick)
        tardiness_vars[order.order_id] = tardiness_var
        weighted_terms.append(order.priority_weight * tardiness_var)

    model.Minimize(sum(weighted_terms))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = cfg.time_limit_seconds
    solver.parameters.random_seed = cfg.random_seed
    solver.parameters.num_search_workers = cfg.num_search_workers

    raw_status = solver.Solve(model)
    status = _map_solver_status(raw_status)
    wall_time = float(solver.WallTime())

    if status not in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE):
        logger.warning(
            "Solver finished with non-solution status '%s' (wall_time=%.3fs).",
            status.value,
            wall_time,
        )
        return ScheduleResult(
            scenario=orders_dataset.scenario,
            status=status,
            horizon_days=cfg.horizon_days,
            time_limit_seconds=cfg.time_limit_seconds,
            random_seed=cfg.random_seed,
            wall_time_seconds=wall_time,
            objective_weighted_tardiness_ticks=None,
            objective_weighted_tardiness_days=None,
            tasks=(),
            order_summaries=(),
            message=f"No valid schedule produced (solver status: {status.value}).",
        )

    scheduled_tasks: list[ScheduledTask] = []
    for order in orders_dataset.orders:
        for skill in CANONICAL_SKILLS:
            key = (order.order_id, skill)
            assigned_engineer: str | None = None
            assigned_duration_ticks = 0
            assigned_secondary = False

            for eng in engineers_dataset.engineers:
                var_entry = assignment_vars.get((order.order_id, skill, eng.engineer_id))
                if var_entry is not None and solver.Value(var_entry[0]) == 1:
                    assigned_engineer = eng.engineer_id
                    assigned_duration_ticks = var_entry[1]
                    assigned_secondary = var_entry[2]
                    break

            assert assigned_engineer is not None
            s_tick = int(solver.Value(task_start[key]))
            e_tick = int(solver.Value(task_end[key]))
            scheduled_tasks.append(
                ScheduledTask(
                    order_id=order.order_id,
                    task_name=skill,
                    assigned_engineer=assigned_engineer,
                    start_tick=s_tick,
                    end_tick=e_tick,
                    duration_ticks=assigned_duration_ticks,
                    is_secondary_skill=assigned_secondary,
                )
            )

    order_summaries: list[OrderSummary] = []
    for order in orders_dataset.orders:
        completion_tick = int(solver.Value(task_end[(order.order_id, final_skill)]))
        tardiness_tick = max(0, completion_tick - order.due_day * TICKS_PER_DAY)
        completion_day = completion_tick / TICKS_PER_DAY
        tardiness_days = tardiness_tick / TICKS_PER_DAY
        order_summaries.append(
            OrderSummary(
                order_id=order.order_id,
                chiller_type=order.chiller_type,
                priority_weight=order.priority_weight,
                due_day=order.due_day,
                completion_day=completion_day,
                tardiness_days=tardiness_days,
                weighted_tardiness_days=order.priority_weight * tardiness_days,
            )
        )

    obj_ticks = int(round(solver.ObjectiveValue()))
    obj_days = obj_ticks / TICKS_PER_DAY

    logger.info(
        "Solver finished: status=%s, weighted_tardiness_days=%.1f, wall_time=%.3fs.",
        status.value,
        obj_days,
        wall_time,
    )

    return ScheduleResult(
        scenario=orders_dataset.scenario,
        status=status,
        horizon_days=cfg.horizon_days,
        time_limit_seconds=cfg.time_limit_seconds,
        random_seed=cfg.random_seed,
        wall_time_seconds=wall_time,
        objective_weighted_tardiness_ticks=obj_ticks,
        objective_weighted_tardiness_days=obj_days,
        tasks=tuple(scheduled_tasks),
        order_summaries=tuple(order_summaries),
        message="Schedule solved successfully.",
    )
