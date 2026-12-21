"""ImpactAnalyzer identifying affected engineers, orders, tasks, and SPOFs."""

from __future__ import annotations

from dataclasses import dataclass

from chiller_optimizer.disruption import FreezePartition
from chiller_optimizer.disruption_engine.updater import PlanningState
from chiller_optimizer.models import TICKS_PER_DAY, ScheduleResult


@dataclass(frozen=True)
class ImpactReport:
    """Structured pre-solve impact summary for a disruption event batch."""

    scenario_id: str
    cutoff_day: int
    affected_engineers: tuple[str, ...]
    affected_orders: tuple[str, ...]
    affected_tasks: tuple[tuple[str, str], ...]
    frozen_completed_count: int
    frozen_in_progress_count: int
    released_in_progress_count: int
    cancelled_orders: tuple[str, ...]
    single_point_of_failure_skills: tuple[str, ...]


class ImpactAnalyzer:
    """Deterministically analyzes which entities a ``PlanningState`` impacts."""

    def analyze(
        self,
        baseline_result: ScheduleResult,
        state: PlanningState,
        freeze_partition: FreezePartition,
    ) -> ImpactReport:
        affected_engineers: set[str] = set()
        affected_orders: set[str] = set(state.cancelled_order_ids)
        affected_tasks: set[tuple[str, str]] = set()

        for lw in state.leave_windows:
            affected_engineers.add(lw.engineer_id)
            l_start = (lw.start_day - 1) * TICKS_PER_DAY
            l_end = lw.end_day * TICKS_PER_DAY
            for task in baseline_result.tasks:
                if task.assigned_engineer == lw.engineer_id:
                    if task.start_tick < l_end and task.end_tick > l_start:
                        affected_orders.add(task.order_id)
                        affected_tasks.add((task.order_id, task.task_name))

        for event in state.applied_events:
            p = event.payload
            if "engineer_id" in p:
                affected_engineers.add(str(p["engineer_id"]))
            if "engineer_ids" in p:
                affected_engineers.update(str(e) for e in p["engineer_ids"])
            if "order_id" in p:
                affected_orders.add(str(p["order_id"]))
            if "order_id" in p and "task_name" in p:
                affected_tasks.add((str(p["order_id"]), str(p["task_name"])))

        for order_id, task_name in (state.task_earliest_start_ticks or {}).keys():
            affected_orders.add(order_id)
            affected_tasks.add((order_id, task_name))

        for order_id, task_name in (state.rework_duration_ticks or {}).keys():
            affected_orders.add(order_id)
            affected_tasks.add((order_id, task_name))

        for skill, b_start, b_end in state.skill_blackout_windows:
            for task in baseline_result.tasks:
                if task.task_name == skill and task.start_tick < b_end and task.end_tick > b_start:
                    affected_orders.add(task.order_id)
                    affected_tasks.add((task.order_id, task.task_name))
                    affected_engineers.add(task.assigned_engineer)

        all_skills = sorted(
            {
                s
                for eng in state.engineers_dataset.engineers
                for s in eng.primary_skills + eng.secondary_skills
            }
        )
        spofs: list[str] = []
        for skill in all_skills:
            qualified = [
                eng
                for eng in state.engineers_dataset.engineers
                if skill in eng.primary_skills or skill in eng.secondary_skills
            ]
            if len(qualified) == 1:
                spofs.append(skill)

        return ImpactReport(
            scenario_id=state.scenario_id,
            cutoff_day=state.cutoff_day,
            affected_engineers=tuple(sorted(affected_engineers)),
            affected_orders=tuple(sorted(affected_orders)),
            affected_tasks=tuple(sorted(affected_tasks)),
            frozen_completed_count=len(freeze_partition.frozen_completed),
            frozen_in_progress_count=len(freeze_partition.frozen_in_progress),
            released_in_progress_count=len(freeze_partition.released_in_progress),
            cancelled_orders=tuple(sorted(state.cancelled_order_ids)),
            single_point_of_failure_skills=tuple(spofs),
        )
