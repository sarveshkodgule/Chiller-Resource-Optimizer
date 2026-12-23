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
    ticks, with extra weight on each order's last step. This removes avoidable
    idle gaps and finishes orders as early as possible. It never changes the
    objective.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, replace
from fractions import Fraction

from ortools.sat.python import cp_model

from chiller_optimizer.eligibility import get_eligible_engineers
from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    TICKS_PER_DAY,
    EngineersDataset,
    LeaveWindow,
    Order,
    OrdersDataset,
    OrderSummary,
    ScheduledTask,
    ScheduleResult,
    SolverStatus,
    leave_tick_ranges,
)

logger = logging.getLogger("chiller_optimizer.scheduler")

DEFAULT_TIME_LIMIT_SECONDS: float = 30.0
DEFAULT_RANDOM_SEED: int = 42
IDLE_GAP_TIME_LIMIT_SECONDS: float = 3.0
# How much an earlier order finish counts against earlier middle steps in the second solve.
ORDER_END_WEIGHT = 10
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
    latest_release_tick: int = 0,
    extra_work_ticks: int = 0,
    buffer_days: int = DEFAULT_HORIZON_BUFFER_DAYS,
) -> int:
    """Estimate a safe planning horizon (days) large enough for sequential work.

    ``latest_release_tick`` is the last moment at which something becomes
    available again. After it, all work could still be done one task at a time.
    """
    total_worst_case_ticks = extra_work_ticks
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
    last_leave_tick = max((lw.end_day * TICKS_PER_DAY for lw in leave_windows), default=0)
    worst_case_end_tick = max(
        min_start_tick + total_worst_case_ticks + total_leave_ticks,
        max(latest_release_tick, last_leave_tick) + total_worst_case_ticks,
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


def rework_label(skill: str, number: int = 1) -> str:
    """Task name for extra work on a step that was already finished."""
    return f"{skill} (rework)" if number == 1 else f"{skill} (rework {number})"


def is_rework_of(task_name: str, skill: str) -> bool:
    return task_name.startswith(f"{skill} (rework")


def _finish_ticks(work_ticks: int, rates: list[Fraction], latest_end: int) -> list[int]:
    """For each start tick, the tick at which ``work_ticks`` of work is done.

    ``rates[t]`` is the work done during tick ``t`` (above 1 with overtime). The
    list stops at the last start that still finishes by ``latest_end``.
    """
    done = [Fraction(0)]
    for rate in rates[:latest_end]:
        done.append(done[-1] + rate)
    finishes: list[int] = []
    end = 0
    for start in range(latest_end):
        while end <= latest_end and done[end] - done[start] < work_ticks:
            end += 1
        if end > latest_end:
            break
        finishes.append(end)
    return finishes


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
    frozen_rework_ticks: dict[tuple[str, str], int] | None = None,
    skill_blackout_windows: tuple[tuple[str, int, int], ...] = (),
    skill_effective_start_ticks: dict[tuple[str, str], int] | None = None,
    engineer_earliest_start_ticks: dict[str, int] | None = None,
    engineer_latest_end_ticks: dict[str, int] | None = None,
    overtime_windows: tuple[tuple[str, int, int, float], ...] = (),
    credited_ticks: dict[tuple[str, str, str], int] | None = None,
) -> ScheduleResult:
    """Build and solve a CP-SAT scheduling model with optional leave/freeze rules.

    ``credited_ticks`` maps (order, skill, engineer) to work that engineer already
    did, so only the remainder is scheduled if the same engineer continues.
    ``rework_duration_ticks`` changes the length of steps that are still open, while
    ``frozen_rework_ticks`` adds a new task after a step that is already frozen.
    ``overtime_windows`` holds (engineer, start_tick, end_tick, extra work per tick).
    """
    cfg = config or SolverConfig()
    if cfg.time_limit_seconds <= 0:
        raise ValueError(f"time_limit_seconds must be > 0, got {cfg.time_limit_seconds}.")
    if cfg.horizon_days is not None and cfg.horizon_days <= 0:
        raise ValueError(f"horizon_days must be > 0, got {cfg.horizon_days}.")

    release_map = task_earliest_start_ticks or {}
    rework_map = rework_duration_ticks or {}
    frozen_rework_map = frozen_rework_ticks or {}
    skill_eff_map = skill_effective_start_ticks or {}
    eng_start_map = engineer_earliest_start_ticks or {}
    eng_end_map = engineer_latest_end_ticks or {}
    credit_map = credited_ticks or {}

    if cfg.horizon_days is not None:
        horizon_days = cfg.horizon_days
    else:
        horizon_days = estimate_horizon_days(
            orders_dataset,
            engineers_dataset,
            leave_windows=leave_windows,
            min_start_tick=min_unfrozen_start_tick,
            latest_release_tick=max(
                [
                    *release_map.values(),
                    *(end for _, _, end in skill_blackout_windows),
                    *skill_eff_map.values(),
                    *eng_start_map.values(),
                    *(t.end_tick for t in frozen_tasks),
                ],
                default=0,
            ),
            extra_work_ticks=sum(max(0, t) for t in rework_map.values()) + sum(frozen_rework_map.values()),
        )

    horizon_ticks = horizon_days * TICKS_PER_DAY
    frozen_map: dict[tuple[str, str], ScheduledTask] = {
        (task.order_id, task.task_name): task for task in frozen_tasks
    }

    def no_plan(message: str) -> ScheduleResult:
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
            message=message,
        )

    model = cp_model.CpModel()
    # Tasks are identified by (order, label): the skill name, or a rework label.
    task_start: dict[tuple[str, str], cp_model.IntVar] = {}
    task_end: dict[tuple[str, str], cp_model.IntVar] = {}
    labels_by_order: dict[str, list[str]] = {}
    engineer_intervals: dict[str, list[cp_model.IntervalVar]] = {
        eng.engineer_id: [] for eng in engineers_dataset.engineers
    }
    assignment_vars: dict[tuple[str, str, str], tuple[cp_model.IntVar, bool]] = {}

    # Leave is a fixed block on the engineer's timeline. Overlapping requests are
    # merged, and leave before the replan start is history that needs no block.
    for leave in leave_windows:
        if leave.engineer_id not in engineer_intervals:
            return no_plan(f"Leave window references unknown engineer '{leave.engineer_id}'.")
    for eng_id, intervals in engineer_intervals.items():
        for start, end in leave_tick_ranges(
            leave_windows, eng_id, from_tick=min_unfrozen_start_tick
        ):
            intervals.append(
                model.NewFixedSizeIntervalVar(start, end - start, f"leave_{eng_id}_{start}")
            )

    overtime_rates: dict[str, list[Fraction]] = {}
    for eng_id, start, end, extra in overtime_windows:
        rates = overtime_rates.setdefault(eng_id, [Fraction(1)] * horizon_ticks)
        for tick in range(max(0, start), min(end, horizon_ticks)):
            rates[tick] += Fraction(str(extra))

    def add_frozen(task: ScheduledTask) -> None:
        key = (task.order_id, task.task_name)
        task_start[key] = model.NewConstant(task.start_tick)
        task_end[key] = model.NewConstant(task.end_tick)
        labels_by_order[task.order_id].append(task.task_name)
        engineer_intervals[task.assigned_engineer].append(
            model.NewFixedSizeIntervalVar(
                task.start_tick,
                task.end_tick - task.start_tick,
                f"frozen_{task.order_id}_{task.task_name}_{task.assigned_engineer}",
            )
        )

    def add_open_task(
        order: Order, skill: str, label: str, *, after: list[cp_model.IntVar], only_rework: bool
    ) -> str | None:
        """Add one task the solver may place. Returns a message if nobody can do it."""
        key = (order.order_id, label)
        eligible = get_eligible_engineers(order, skill, engineers_dataset)
        if not eligible:
            return f"No eligible engineer for order '{order.order_id}' task '{skill}'."

        lb_start = max(min_unfrozen_start_tick, release_map.get((order.order_id, skill), 0))
        if lb_start > horizon_ticks:
            return (
                f"Horizon of {horizon_days} days is earlier than release tick {lb_start}."
            )
        start_var = model.NewIntVar(lb_start, horizon_ticks, f"start_{order.order_id}_{label}")
        end_var = model.NewIntVar(lb_start, horizon_ticks, f"end_{order.order_id}_{label}")
        task_start[key] = start_var
        task_end[key] = end_var
        labels_by_order[order.order_id].append(label)
        for earlier_end in after:
            model.Add(start_var >= earlier_end)

        option_bools: list[cp_model.IntVar] = []
        for decision in eligible:
            assert decision.duration_ticks is not None
            eng_id = decision.engineer_id
            if only_rework:
                work_ticks = frozen_rework_map[(order.order_id, skill)]
            else:
                credit = credit_map.get((order.order_id, skill, eng_id), 0)
                extra = rework_map.get((order.order_id, skill), 0)
                work_ticks = max(1, max(1, decision.duration_ticks - credit) + extra)

            opt_lb = max(
                lb_start, skill_eff_map.get((eng_id, skill), 0), eng_start_map.get(eng_id, 0)
            )
            opt_ub = min(horizon_ticks, eng_end_map.get(eng_id, horizon_ticks))
            name = f"{order.order_id}_{label}_{eng_id}"
            rates = overtime_rates.get(eng_id)
            # With overtime, the length depends on how much of it falls in the window.
            finishes = _finish_ticks(work_ticks, rates, max(0, opt_ub)) if rates else None
            latest_start = (opt_ub - work_ticks) if finishes is None else len(finishes) - 1
            if opt_lb > latest_start:
                continue

            assign_bool = model.NewBoolVar(f"assign_{name}")
            opt_start = model.NewIntVar(opt_lb, latest_start, f"opt_s_{name}")
            opt_end = model.NewIntVar(opt_lb + 1, opt_ub, f"opt_e_{name}")
            if finishes is None:
                size: cp_model.IntVar | int = work_ticks
            else:
                size = model.NewIntVar(1, work_ticks, f"opt_d_{name}")
                model.AddElement(opt_start, finishes, opt_end)
            opt_interval = model.NewOptionalIntervalVar(
                opt_start, size, opt_end, assign_bool, f"int_{name}"
            )
            model.Add(start_var == opt_start).OnlyEnforceIf(assign_bool)
            model.Add(end_var == opt_end).OnlyEnforceIf(assign_bool)

            engineer_intervals[eng_id].append(opt_interval)
            option_bools.append(assign_bool)
            for b_idx, (b_skill, b_start, b_end) in enumerate(skill_blackout_windows):
                if b_skill != skill or b_end <= b_start:
                    continue
                blackout = model.NewFixedSizeIntervalVar(
                    b_start, b_end - b_start, f"skill_blk_{name}_{b_idx}"
                )
                model.AddNoOverlap([opt_interval, blackout])
            assignment_vars[(order.order_id, label, eng_id)] = (
                assign_bool,
                decision.is_secondary_skill,
            )

        if not option_bools:
            return (
                f"Horizon of {horizon_days} days is too short for "
                f"order '{order.order_id}' task '{skill}'."
            )
        model.AddExactlyOne(option_bools)
        return None

    for order in orders_dataset.orders:
        labels_by_order[order.order_id] = []
        # Ends that every later open step of this order has to wait for.
        wait_for: list[cp_model.IntVar] = []
        for skill in CANONICAL_SKILLS:
            key = (order.order_id, skill)
            main = frozen_map.get(key)
            frozen_here = ([main] if main else []) + [
                t
                for t in frozen_tasks
                if t.order_id == order.order_id and is_rework_of(t.task_name, skill)
            ]
            for task in frozen_here:
                if task.end_tick > horizon_ticks:
                    return no_plan(
                        f"Horizon of {horizon_days} days is too short for frozen task "
                        f"'{task.order_id}/{task.task_name}'."
                    )
                add_frozen(task)
                wait_for.append(task_end[(task.order_id, task.task_name)])

            if order.order_id in cancelled_order_ids:
                # Keep the history above, but plan no further work.
                continue

            if main is None:
                problem = add_open_task(order, skill, skill, after=wait_for, only_rework=False)
                label = skill
            elif key in frozen_rework_map:
                label = rework_label(skill, len(frozen_here))
                problem = add_open_task(order, skill, label, after=wait_for, only_rework=True)
            else:
                continue
            if problem:
                return no_plan(problem)
            wait_for = [task_end[(order.order_id, label)]]

    for intervals in engineer_intervals.values():
        if len(intervals) > 1:
            model.AddNoOverlap(intervals)

    weighted_terms: list[cp_model.LinearExpr] = []
    for order in orders_dataset.orders:
        if order.order_id in cancelled_order_ids:
            continue
        due_tick = order.due_day * TICKS_PER_DAY
        tardiness_var = model.NewIntVar(0, horizon_ticks, f"tardiness_{order.order_id}")
        for label in labels_by_order[order.order_id]:
            if label not in CANONICAL_SKILLS[:-1]:
                model.Add(tardiness_var >= task_end[(order.order_id, label)] - due_tick)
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
        order_ends = [task_end[(oid, labels[-1])] for oid, labels in labels_by_order.items() if labels]
        model.Minimize(ORDER_END_WEIGHT * sum(order_ends) + sum(task_end.values()))
        # Finished work is constant. Constants share variables, which must not be hinted twice.
        for key in task_start:
            if key not in frozen_map:
                model.AddHint(task_start[key], solver.Value(task_start[key]))
                model.AddHint(task_end[key], solver.Value(task_end[key]))
        compact_solver = cp_model.CpSolver()
        compact_solver.parameters.max_time_in_seconds = min(
            cfg.time_limit_seconds, IDLE_GAP_TIME_LIMIT_SECONDS
        )
        compact_solver.parameters.random_seed = cfg.random_seed
        compact_solver.parameters.num_search_workers = cfg.num_search_workers
        compact_status = compact_solver.Solve(model)
        if compact_status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            solver = compact_solver
        else:
            logger.warning(
                "Idle-gap removal was skipped (%s).", compact_solver.StatusName(compact_status)
            )
        wall_time += float(compact_solver.WallTime())

    scheduled_tasks: list[ScheduledTask] = []
    for order in orders_dataset.orders:
        for label in labels_by_order[order.order_id]:
            key = (order.order_id, label)
            if key in frozen_map:
                scheduled_tasks.append(frozen_map[key])
                continue
            engineer_id, is_secondary = next(
                (eng.engineer_id, entry[1])
                for eng in engineers_dataset.engineers
                if (entry := assignment_vars.get((*key, eng.engineer_id))) is not None
                and solver.Value(entry[0]) == 1
            )
            s_tick = int(solver.Value(task_start[key]))
            e_tick = int(solver.Value(task_end[key]))
            scheduled_tasks.append(
                ScheduledTask(
                    order_id=order.order_id,
                    task_name=label,
                    assigned_engineer=engineer_id,
                    start_tick=s_tick,
                    end_tick=e_tick,
                    duration_ticks=e_tick - s_tick,
                    is_secondary_skill=is_secondary,
                )
            )

    order_summaries: list[OrderSummary] = []
    for order in orders_dataset.orders:
        if order.order_id in cancelled_order_ids:
            continue
        completion_tick = max(
            int(solver.Value(task_end[(order.order_id, label)]))
            for label in labels_by_order[order.order_id]
        )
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
