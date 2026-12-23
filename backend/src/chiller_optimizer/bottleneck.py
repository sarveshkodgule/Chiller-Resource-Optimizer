"""Engineer utilization and what-if bottleneck analysis.

Utilization alone does not reveal the bottleneck: an engineer can be lightly
loaded overall and still delay every order that waits for them. The bottleneck
is therefore measured directly. For each engineer, one identical extra copy is
added, the schedule is solved again, and the drop in weighted tardiness is
recorded. The engineer whose extra copy helps most is the primary bottleneck.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

from chiller_optimizer.eligibility import get_eligible_engineers
from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    Engineer,
    EngineersDataset,
    LeaveWindow,
    OrdersDataset,
    ScheduledTask,
    ScheduleResult,
)

WHAT_IF_THREADS = 4

SolveWithTeam = Callable[[EngineersDataset], ScheduleResult]


@dataclass(frozen=True)
class UtilizationRow:
    """Assigned vs. available days for one engineer over the schedule makespan."""

    engineer_id: str
    name: str
    assigned_days: float
    available_days: float
    utilization_pct: float


@dataclass(frozen=True)
class BottleneckRow:
    """Effect of adding one identical extra engineer on weighted tardiness."""

    engineer_id: str
    name: str
    primary_skills: tuple[str, ...]
    weighted_tardiness_with_extra: float
    improvement_days: float


@dataclass(frozen=True)
class SinglePointTask:
    """An order task that exactly one engineer is allowed to perform."""

    order_id: str
    capacity_tr: int
    skill: str
    only_engineer_id: str
    only_engineer_name: str


def compute_utilization(
    tasks: Iterable[ScheduledTask],
    engineers_dataset: EngineersDataset,
    leave_windows: tuple[LeaveWindow, ...] = (),
) -> tuple[UtilizationRow, ...]:
    """Return utilization = assigned days / (makespan - leave days inside it)."""
    task_list = list(tasks)
    makespan = max((t.end_day for t in task_list), default=0.0)
    rows: list[UtilizationRow] = []
    for eng in engineers_dataset.engineers:
        assigned = sum(
            t.duration_days for t in task_list if t.assigned_engineer == eng.engineer_id
        )
        leave = sum(
            max(0.0, min(float(lw.end_day), makespan) - (lw.start_day - 1))
            for lw in leave_windows
            if lw.engineer_id == eng.engineer_id
        )
        available = max(0.0, makespan - leave)
        rows.append(
            UtilizationRow(
                engineer_id=eng.engineer_id,
                name=eng.name,
                assigned_days=round(assigned, 2),
                available_days=round(available, 2),
                utilization_pct=round(100.0 * assigned / available, 1) if available else 0.0,
            )
        )
    return tuple(rows)


def find_single_point_tasks(
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    *,
    excluded_order_ids: frozenset[str] = frozenset(),
) -> tuple[SinglePointTask, ...]:
    """List tasks with one eligible engineer, honouring per-order TR limits."""
    names = {e.engineer_id: e.name for e in engineers_dataset.engineers}
    found: list[SinglePointTask] = []
    for order in orders_dataset.orders:
        if order.order_id in excluded_order_ids:
            continue
        for skill in CANONICAL_SKILLS:
            eligible = get_eligible_engineers(order, skill, engineers_dataset)
            if len(eligible) == 1:
                only = eligible[0].engineer_id
                found.append(
                    SinglePointTask(order.order_id, order.capacity_tr, skill, only, names[only])
                )
    return tuple(found)


def describe_single_points(points: Iterable[SinglePointTask]) -> list[str]:
    """Group single-point tasks into one readable line per skill and engineer."""
    grouped: dict[tuple[str, str, str], list[str]] = {}
    for p in points:
        key = (p.skill, p.only_engineer_id, p.only_engineer_name)
        grouped.setdefault(key, []).append(f"{p.order_id} ({p.capacity_tr} TR)")
    return [
        f"**{skill}**: only {eng_id} ({name}) can do {', '.join(orders)}."
        for (skill, eng_id, name), orders in grouped.items()
    ]


def rank_bottlenecks(
    engineers_dataset: EngineersDataset,
    current_weighted_tardiness: float,
    solve_with_team: SolveWithTeam,
) -> tuple[BottleneckRow, ...]:
    """Rank engineers by the tardiness removed when one extra copy is added.

    Engineers whose what-if run gives no proven optimum are left out, because
    their improvement would not be comparable.
    """

    def solve_with_extra(eng: Engineer) -> ScheduleResult:
        extra = replace(eng, engineer_id=f"{eng.engineer_id}-EXTRA", name=f"{eng.name} (extra)")
        return solve_with_team(
            replace(engineers_dataset, engineers=engineers_dataset.engineers + (extra,))
        )

    # Each run is an independent single-threaded solve, so a few can run at once.
    with ThreadPoolExecutor(max_workers=WHAT_IF_THREADS) as pool:
        results = list(pool.map(solve_with_extra, engineers_dataset.engineers))

    rows: list[BottleneckRow] = []
    for eng, result in zip(engineers_dataset.engineers, results, strict=True):
        if result.status.value != "OPTIMAL":
            continue
        after = float(result.objective_weighted_tardiness_days or 0.0)
        rows.append(
            BottleneckRow(
                engineer_id=eng.engineer_id,
                name=eng.name,
                primary_skills=eng.primary_skills,
                weighted_tardiness_with_extra=after,
                improvement_days=round(current_weighted_tardiness - after, 2),
            )
        )
    return tuple(sorted(rows, key=lambda r: (-r.improvement_days, r.engineer_id)))


def primary_bottlenecks(ranking: tuple[BottleneckRow, ...]) -> tuple[BottleneckRow, ...]:
    """Return every engineer tied for the largest positive improvement."""
    if not ranking or ranking[0].improvement_days <= 0:
        return ()
    best = ranking[0].improvement_days
    return tuple(r for r in ranking if r.improvement_days == best)
