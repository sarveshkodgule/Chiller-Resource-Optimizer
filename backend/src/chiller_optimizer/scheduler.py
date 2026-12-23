"""Google OR-Tools CP-SAT scheduler for baseline and disrupted resource allocation.

Time representation (half-open intervals ``[start_tick, end_tick)``):
- ``TICKS_PER_DAY = 2`` (each tick = 0.5 working day).
- Tick 0 = 0.0 elapsed working days (start of Day 1).
- Tick 2 = 1.0 elapsed working days (end of Day 1 / start of Day 2).
- Tick 4 = 2.0 elapsed working days (end of Day 2 / start of Day 3).
- Tick ``2 * d`` = ``d.0`` elapsed working days (end of Day ``d``).
- Leave window Days ``[start_day, end_day]`` (inclusive) maps to half-open
  ticks ``[(start_day - 1) * 2, end_day * 2)``.
- ``tardiness_ticks[o] = max(0, completion_tick[o] - 2 * due_day[o])``.

Objective:
    Minimize ``sum(priority_weight[o] * tardiness_ticks[o])``
which is exactly ``2 * sum(priority_weight[o] * tardiness_days[o])``.

Tie-breaker:
    Many schedules can share the same minimum tardiness. When that minimum is
    proven, a second solve keeps it fixed and minimizes the sum of task end
    ticks, which removes avoidable idle gaps. It never changes the objective.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, Decimal

from ortools.sat.python import cp_model

from chiller_optimizer.eligibility import get_eligible_engineers
from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    TICKS_PER_DAY,
    EngineersDataset,
    LeaveWindow,
    OrdersDataset,
    OrderSummary,
    ScheduledTask,
    ScheduleResult,
    SolverStatus,
)

logger = logging.getLogger("chiller_optimizer.scheduler")

DEFAULT_TIME_LIMIT_SECONDS: float = 30.0
DEFAULT_RANDOM_SEED: int = 42
IDLE_GAP_TIME_LIMIT_SECONDS: float = 3.0
WHAT_IF_TIME_LIMIT_SECONDS: float = 4.0
DEFAULT_HORIZON_BUFFER_DAYS: int = 5


@dataclass(frozen=True)
class SolverConfig:
    """Configuration options for the CP-SAT solver.

    When ``horizon_days`` is ``None``, a safe upper-bound horizon is estimated
    automatically from total worst-case task durations, leave windows, and the
    earliest release tick.
    """

    horizon_days: int | None = None
    time_limit_seconds: float = DEFAULT_TIME_LIMIT_SECONDS
    random_seed: int = DEFAULT_RANDOM_SEED
    num_search_workers: int = 1
    remove_idle_gaps: bool = True


def what_if_config(config: SolverConfig) -> SolverConfig:
    """Faster settings for what-if solves, where only the objective value matters."""
    return replace(
        config,
        remove_idle_gaps=False,
        time_limit_seconds=min(config.time_limit_seconds, WHAT_IF_TIME_LIMIT_SECONDS),
    )


def estimate_horizon_days(
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    *,
    leave_windows: tuple[LeaveWindow, ...] = (),
    min_start_tick: int = 0,
    buffer_days: int = DEFAULT_HORIZON_BUFFER_DAYS,
) -> int:
    """Estimate a safe planning horizon (days) large enough for sequential work."""
    total_worst_case_ticks = 0
    for order in orders_dataset.orders:
        for skill in CANONICAL_SKILLS:
            eligible = get_eligible_engineers(order, skill, engineers_dataset)
            if eligible:
                max_dur = max(d.duration_ticks for d in eligible if d.duration_ticks is not None)
                total_worst_case_ticks += max_dur

    total_leave_ticks = sum(
        (leave.end_day - leave.start_day + 1) * TICKS_PER_DAY
        for leave in leave_windows
    )
    max_due_tick = max((order.due_day * TICKS_PER_DAY for order in orders_dataset.orders), default=0)
    worst_case_end_tick = max(
        min_start_tick + total_worst_case_ticks + total_leave_ticks,
        max_due_tick,
    )
    return int(math.ceil(worst_case_end_tick / TICKS_PER_DAY)) + buffer_days


def _map_solver_status(status_code: int) -> SolverStatus:
    mapping = {
        cp_model.OPTIMAL: SolverStatus.OPTIMAL,
        cp_model.FEASIBLE: SolverStatus.FEASIBLE,
        cp_model.INFEASIBLE: SolverStatus.INFEASIBLE,
        cp_model.MODEL_INVALID: SolverStatus.MODEL_INVALID,
        cp_model.UNKNOWN: SolverStatus.UNKNOWN,
    }
    return mapping.get(status_code, SolverStatus.UNKNOWN)


def solve_schedule(
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    config: SolverConfig | None = None,
    *,
    leave_windows: tuple[LeaveWindow, ...] = (),
    frozen_tasks: tuple[ScheduledTask, ...] = (),
    min_unfrozen_start_tick: int = 0,
    task_earliest_start_ticks: dict[tuple[str, str], int] | None = None,
    cancelled_order_ids: frozenset[str] = frozenset(),
    rework_duration_ticks: dict[tuple[str, str], int] | None = None,
    skill_blackout_windows: tuple[tuple[str, int, int], ...] = (),
    skill_effective_start_ticks: dict[tuple[str, str], int] | None = None,
    engineer_earliest_start_ticks: dict[str, int] | None = None,
    engineer_latest_end_ticks: dict[str, int] | None = None,
    overtime_extra_by_engineer: dict[str, float] | None = None,
    credited_ticks: dict[tuple[str, str, str], int] | None = None,
) -> ScheduleResult:
    """Build and solve a CP-SAT scheduling model with optional leave/freeze rules.

    ``credited_ticks`` maps (order, skill, engineer) to work that engineer already
    did, so only the remainder is scheduled if the same engineer continues.
    """
    cfg = config or SolverConfig()
    if cfg.time_limit_seconds <= 0:
        raise ValueError(f"time_limit_seconds must be > 0, got {cfg.time_limit_seconds}.")
    if cfg.horizon_days is not None and cfg.horizon_days <= 0:
        raise ValueError(f"horizon_days must be > 0, got {cfg.horizon_days}.")

    if cfg.horizon_days is not None:
        horizon_days = cfg.horizon_days
    else:
        horizon_days = estimate_horizon_days(
            orders_dataset,
            engineers_dataset,
            leave_windows=leave_windows,
            min_start_tick=min_unfrozen_start_tick,
        )

    horizon_ticks = horizon_days * TICKS_PER_DAY
    frozen_map: dict[tuple[str, str], ScheduledTask] = {
        (task.order_id, task.task_name): task for task in frozen_tasks
    }
    release_map = task_earliest_start_ticks or {}
    rework_map = rework_duration_ticks or {}
    skill_eff_map = skill_effective_start_ticks or {}
    eng_start_map = engineer_earliest_start_ticks or {}
    eng_end_map = engineer_latest_end_ticks or {}
    overtime_map = overtime_extra_by_engineer or {}
    credit_map = credited_ticks or {}
    model = cp_model.CpModel()

    task_start: dict[tuple[str, str], cp_model.IntVar] = {}
    task_end: dict[tuple[str, str], cp_model.IntVar] = {}
    engineer_intervals: dict[str, list[cp_model.IntervalVar]] = {
        eng.engineer_id: [] for eng in engineers_dataset.engineers
    }
    assignment_vars: dict[tuple[str, str, str], tuple[cp_model.IntVar, int, bool]] = {}

    # Add leave windows as fixed non-movable intervals on each engineer's timeline.
    for idx, leave in enumerate(leave_windows):
        if leave.engineer_id not in engineer_intervals:
            return ScheduleResult(
                scenario=orders_dataset.scenario,
                status=SolverStatus.INFEASIBLE,
                horizon_days=horizon_days,
                time_limit_seconds=cfg.time_limit_seconds,
                random_seed=cfg.random_seed,
                wall_time_seconds=0.0,
                objective_weighted_tardiness_ticks=None,
                objective_weighted_tardiness_days=None,
                tasks=(),
                order_summaries=(),
                message=f"Leave window references unknown engineer '{leave.engineer_id}'.",
            )
        leave_start_tick = (leave.start_day - 1) * TICKS_PER_DAY
        leave_end_tick = leave.end_day * TICKS_PER_DAY
        leave_dur_ticks = leave_end_tick - leave_start_tick
        if leave_dur_ticks > 0:
            fixed_leave = model.NewFixedSizeIntervalVar(
                leave_start_tick,
                leave_dur_ticks,
                f"leave_{leave.engineer_id}_{idx}",
            )
            engineer_intervals[leave.engineer_id].append(fixed_leave)

    for order in orders_dataset.orders:
        prev_end: cp_model.IntVar | None = None
        for skill in CANONICAL_SKILLS:
            key = (order.order_id, skill)
            frozen = frozen_map.get(key)

            if frozen is not None:
                if frozen.end_tick > horizon_ticks:
                    return ScheduleResult(
                        scenario=orders_dataset.scenario,
                        status=SolverStatus.INFEASIBLE,
                        horizon_days=horizon_days,
                        time_limit_seconds=cfg.time_limit_seconds,
                        random_seed=cfg.random_seed,
                        wall_time_seconds=0.0,
                        objective_weighted_tardiness_ticks=None,
                        objective_weighted_tardiness_days=None,
                        tasks=(),
                        order_summaries=(),
                        message=(
                            f"Horizon of {horizon_days} days is too short for frozen task "
                            f"'{frozen.order_id}/{frozen.task_name}'."
                        ),
                    )
                start_var = model.NewConstant(frozen.start_tick)
                end_var = model.NewConstant(frozen.end_tick)
                task_start[key] = start_var
                task_end[key] = end_var
                if prev_end is not None:
                    model.Add(start_var >= prev_end)
                prev_end = end_var

                fixed_interval = model.NewFixedSizeIntervalVar(
                    frozen.start_tick,
                    frozen.duration_ticks,
                    f"frozen_{order.order_id}_{skill}_{frozen.assigned_engineer}",
                )
                engineer_intervals[frozen.assigned_engineer].append(fixed_interval)
                continue

            if order.order_id in cancelled_order_ids:
                # Preserve historical frozen tasks above; drop unfinished cancelled tasks.
                continue

            eligible_decisions = get_eligible_engineers(order, skill, engineers_dataset)
            if not eligible_decisions:
                return ScheduleResult(
                    scenario=orders_dataset.scenario,
                    status=SolverStatus.INFEASIBLE,
                    horizon_days=horizon_days,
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

            lb_start = max(min_unfrozen_start_tick, release_map.get(key, 0))
            extra_rework_ticks = rework_map.get(key, 0)
            if lb_start > horizon_ticks:
                return ScheduleResult(
                    scenario=orders_dataset.scenario,
                    status=SolverStatus.INFEASIBLE,
                    horizon_days=horizon_days,
                    time_limit_seconds=cfg.time_limit_seconds,
                    random_seed=cfg.random_seed,
                    wall_time_seconds=0.0,
                    objective_weighted_tardiness_ticks=None,
                    objective_weighted_tardiness_days=None,
                    tasks=(),
                    order_summaries=(),
                    message=(
                        f"Horizon of {horizon_days} days is earlier than release tick "
                        f"{lb_start}."
                    ),
                )

            start_var = model.NewIntVar(lb_start, horizon_ticks, f"start_{order.order_id}_{skill}")
            end_var = model.NewIntVar(lb_start, horizon_ticks, f"end_{order.order_id}_{skill}")
            task_start[key] = start_var
            task_end[key] = end_var

            if prev_end is not None:
                model.Add(start_var >= prev_end)
            prev_end = end_var

            option_bools: list[cp_model.IntVar] = []
            for decision in eligible_decisions:
                assert decision.duration_ticks is not None
                credit = credit_map.get((order.order_id, skill, decision.engineer_id), 0)
                base_dur_ticks = max(1, decision.duration_ticks - credit) + extra_rework_ticks
                extra_ot = overtime_map.get(decision.engineer_id, 0.0)
                if extra_ot > 0:
                    scaled = Decimal(base_dur_ticks) / (Decimal("1") + Decimal(str(extra_ot)))
                    dur_ticks = max(1, int(scaled.to_integral_value(rounding=ROUND_CEILING)))
                else:
                    dur_ticks = base_dur_ticks

                opt_lb = max(
                    lb_start,
                    skill_eff_map.get((decision.engineer_id, skill), 0),
                    eng_start_map.get(decision.engineer_id, 0),
                )
                opt_ub = min(
                    horizon_ticks,
                    eng_end_map.get(decision.engineer_id, horizon_ticks),
                )
                if opt_lb + dur_ticks > opt_ub:
                    continue

                assign_bool = model.NewBoolVar(
                    f"assign_{order.order_id}_{skill}_{decision.engineer_id}"
                )
                opt_start = model.NewIntVar(
                    opt_lb,
                    opt_ub - dur_ticks,
                    f"opt_s_{order.order_id}_{skill}_{decision.engineer_id}",
                )
                opt_end = model.NewIntVar(
                    opt_lb + dur_ticks,
                    opt_ub,
                    f"opt_e_{order.order_id}_{skill}_{decision.engineer_id}",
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
                for b_idx, (b_skill, b_start, b_end) in enumerate(skill_blackout_windows):
                    if b_skill != skill or b_end <= b_start:
                        continue
                    b_interval = model.NewFixedSizeIntervalVar(
                        b_start,
                        b_end - b_start,
                        f"skill_blk_{order.order_id}_{skill}_{decision.engineer_id}_{b_idx}",
                    )
                    model.AddNoOverlap([opt_interval, b_interval])
                assignment_vars[(order.order_id, skill, decision.engineer_id)] = (
                    assign_bool,
                    dur_ticks,
                    decision.is_secondary_skill,
                )

            if not option_bools:
                return ScheduleResult(
                    scenario=orders_dataset.scenario,
                    status=SolverStatus.INFEASIBLE,
                    horizon_days=horizon_days,
                    time_limit_seconds=cfg.time_limit_seconds,
                    random_seed=cfg.random_seed,
                    wall_time_seconds=0.0,
                    objective_weighted_tardiness_ticks=None,
                    objective_weighted_tardiness_days=None,
                    tasks=(),
                    order_summaries=(),
                    message=(
                        f"Horizon of {horizon_days} days is too short for "
                        f"order '{order.order_id}' task '{skill}'."
                    ),
                )

            model.AddExactlyOne(option_bools)

    for intervals in engineer_intervals.values():
        if len(intervals) > 1:
            model.AddNoOverlap(intervals)

    final_skill = CANONICAL_SKILLS[-1]
    weighted_terms: list[cp_model.LinearExpr] = []

    for order in orders_dataset.orders:
        if order.order_id in cancelled_order_ids:
            continue
        completion_var = task_end[(order.order_id, final_skill)]
        due_tick = order.due_day * TICKS_PER_DAY
        tardiness_var = model.NewIntVar(0, horizon_ticks, f"tardiness_{order.order_id}")
        model.Add(tardiness_var >= completion_var - due_tick)
        weighted_terms.append(order.priority_weight * tardiness_var)

    weighted_tardiness = sum(weighted_terms)
    model.Minimize(weighted_tardiness)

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
            horizon_days=horizon_days,
            time_limit_seconds=cfg.time_limit_seconds,
            random_seed=cfg.random_seed,
            wall_time_seconds=wall_time,
            objective_weighted_tardiness_ticks=None,
            objective_weighted_tardiness_days=None,
            tasks=(),
            order_summaries=(),
            message=f"No valid schedule produced (solver status: {status.value}).",
        )

    obj_ticks = int(round(solver.ObjectiveValue()))

    if cfg.remove_idle_gaps and status == SolverStatus.OPTIMAL and weighted_terms:
        model.Add(weighted_tardiness == obj_ticks)
        model.Minimize(sum(task_end.values()))
        for var in (*task_start.values(), *task_end.values()):
            model.AddHint(var, solver.Value(var))
        compact_solver = cp_model.CpSolver()
        compact_solver.parameters.max_time_in_seconds = min(
            cfg.time_limit_seconds, IDLE_GAP_TIME_LIMIT_SECONDS
        )
        compact_solver.parameters.random_seed = cfg.random_seed
        compact_solver.parameters.num_search_workers = cfg.num_search_workers
        if compact_solver.Solve(model) in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            solver = compact_solver
        wall_time += float(compact_solver.WallTime())

    scheduled_tasks: list[ScheduledTask] = []
    for order in orders_dataset.orders:
        for skill in CANONICAL_SKILLS:
            key = (order.order_id, skill)
            frozen = frozen_map.get(key)
            if frozen is not None:
                scheduled_tasks.append(frozen)
                continue

            if order.order_id in cancelled_order_ids:
                continue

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
        if order.order_id in cancelled_order_ids:
            continue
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

    obj_days = obj_ticks / TICKS_PER_DAY

    logger.info(
        "Solver finished: scenario=%s, status=%s, horizon=%dd, weighted_tardiness_days=%.1f, "
        "wall_time=%.3fs.",
        orders_dataset.scenario,
        status.value,
        horizon_days,
        obj_days,
        wall_time,
    )

    return ScheduleResult(
        scenario=orders_dataset.scenario,
        status=status,
        horizon_days=horizon_days,
        time_limit_seconds=cfg.time_limit_seconds,
        random_seed=cfg.random_seed,
        wall_time_seconds=wall_time,
        objective_weighted_tardiness_ticks=obj_ticks,
        objective_weighted_tardiness_days=obj_days,
        tasks=tuple(scheduled_tasks),
        order_summaries=tuple(order_summaries),
        message="Schedule solved successfully.",
    )


def solve_baseline_schedule(
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    config: SolverConfig | None = None,
) -> ScheduleResult:
    """Build and solve the Scenario 1 CP-SAT scheduling model."""
    return solve_schedule(orders_dataset, engineers_dataset, config)
