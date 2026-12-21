"""Validated read-only and proposal-only backend tools for the Management Assistant.

Every answer produced by the assistant is grounded in outputs from these
deterministic functions. No tool ever fabricates schedules, skills, or approvals.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from chiller_optimizer.disruption_engine import (
    EventManager,
    MitigationRecommendationEngine,
    PlanningDataUpdater,
    ScheduleComparator,
    ScheduleReoptimizer,
    parse_disruption_text,
)
from chiller_optimizer.disruption_engine.events import EventValidationError
from chiller_optimizer.disruption_engine.validator import EventValidator
from chiller_optimizer.models import EngineersDataset, OrdersDataset, ScheduleResult
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule


class AssistantToolchain:
    """Deterministic backend tools callable by ``ManagementAssistant``."""

    def __init__(
        self,
        orders_dataset: OrdersDataset,
        engineers_dataset: EngineersDataset,
        *,
        cutoff_day: int = 3,
        events: list[dict[str, Any]] | None = None,
        config: SolverConfig | None = None,
        run_simulations: bool = True,
    ) -> None:
        self._orders_ds = orders_dataset
        self._engineers_ds = engineers_dataset
        self._cutoff_day = cutoff_day
        self._events = events or []
        self._config = config or SolverConfig()
        self._run_simulations = run_simulations
        self._baseline: ScheduleResult | None = None
        self._reopt = None
        self._comparison = None

    def _ensure_solved(self) -> tuple[ScheduleResult, Any, Any]:
        if self._baseline is None:
            self._baseline = solve_baseline_schedule(
                self._orders_ds, self._engineers_ds, self._config
            )
        if self._events and self._reopt is None and self._baseline.has_solution:
            batch = EventValidator(
                existing_order_ids={o.order_id for o in self._orders_ds.orders},
                valid_engineer_ids={e.engineer_id for e in self._engineers_ds.engineers},
            ).validate_batch_dict(
                {
                    "scenario_id": "assistant_context",
                    "cutoff_day": self._cutoff_day,
                    "events": self._events,
                }
            )
            manager = EventManager()
            state = PlanningDataUpdater().apply_batch(
                self._orders_ds, self._engineers_ds, batch, event_manager=manager
            )
            self._reopt = ScheduleReoptimizer().reoptimize(
                self._baseline, state, self._config, event_manager=manager
            )
            self._comparison = ScheduleComparator().compare(self._baseline, self._reopt)
        return self._baseline, self._reopt, self._comparison

    def explain_order_delay(self, order_id: str) -> dict[str, Any]:
        baseline, reopt, comparison = self._ensure_solved()
        active_result = reopt.result if reopt is not None else baseline
        summary = next(
            (s for s in active_result.order_summaries if s.order_id.upper() == order_id.upper()),
            None,
        )
        if summary is None:
            return {
                "found": False,
                "order_id": order_id,
                "message": f"Order '{order_id}' not found in active schedule.",
            }
        tasks = [
            {
                "task_name": t.task_name,
                "assigned_engineer": t.assigned_engineer,
                "start_day": t.start_day,
                "end_day": t.end_day,
                "duration_days": t.duration_days,
                "is_secondary_skill": t.is_secondary_skill,
            }
            for t in active_result.tasks
            if t.order_id == summary.order_id
        ]
        comp_row = (
            next(
                (asdict(c) for c in comparison.order_comparisons if c.order_id == summary.order_id),
                None,
            )
            if comparison is not None
            else None
        )
        return {
            "found": True,
            "solver_status": active_result.status.value,
            "order_summary": asdict(summary),
            "comparison": comp_row,
            "tasks": tasks,
        }

    def summarize_engineer_workload(self) -> dict[str, Any]:
        baseline, reopt, comparison = self._ensure_solved()
        if comparison is not None:
            return {
                "solver_status": comparison.solver_status,
                "bottleneck_skills": list(comparison.bottleneck_skills),
                "engineers": [asdict(row) for row in comparison.engineer_utilization],
            }
        makespan = max((t.end_day for t in baseline.tasks), default=1.0)
        rows = []
        for eng in self._engineers_ds.engineers:
            assigned = sum(
                t.duration_days for t in baseline.tasks if t.assigned_engineer == eng.engineer_id
            )
            rows.append(
                {
                    "engineer_id": eng.engineer_id,
                    "name": eng.name,
                    "assigned_days": round(assigned, 2),
                    "available_days": round(makespan, 2),
                    "utilization_pct": round((assigned / makespan) * 100.0, 1) if makespan > 0 else 0.0,
                }
            )
        return {"solver_status": baseline.status.value, "engineers": rows}

    def propose_disruption_event(self, text: str) -> dict[str, Any]:
        try:
            parsed = parse_disruption_text(
                text,
                self._orders_ds,
                self._engineers_ds,
                cutoff_day=self._cutoff_day,
            )
            return {
                "proposal_only": True,
                "approval_status": "PENDING_APPROVAL",
                "parser_mode": parsed.parser_mode,
                "warnings": list(parsed.warnings),
                "batch": parsed.batch_dict,
            }
        except EventValidationError as exc:
            return {
                "proposal_only": True,
                "approval_status": "REJECTED_INVALID",
                "error": str(exc),
            }

    def explain_schedule_changes(self) -> dict[str, Any]:
        baseline, reopt, comparison = self._ensure_solved()
        if comparison is None:
            return {
                "has_disruption": False,
                "baseline_status": baseline.status.value,
                "baseline_weighted_tardiness_days": baseline.objective_weighted_tardiness_days,
                "message": "No disruption events supplied; showing baseline only.",
            }
        return {
            "has_disruption": True,
            "solver_status": comparison.solver_status,
            "weighted_tardiness_before": comparison.weighted_tardiness_before,
            "weighted_tardiness_after": comparison.weighted_tardiness_after,
            "weighted_tardiness_delta": comparison.weighted_tardiness_delta,
            "orders_delayed": comparison.orders_delayed_count,
            "orders_improved": comparison.orders_improved_count,
            "order_comparisons": [asdict(c) for c in comparison.order_comparisons],
        }

    def explain_infeasibility(self) -> dict[str, Any]:
        baseline, reopt, comparison = self._ensure_solved()
        active = reopt.result if reopt is not None else baseline
        return {
            "solver_status": active.status.value,
            "is_feasible": active.has_solution,
            "message": active.message,
            "infeasible_tasks": list(comparison.infeasible_tasks) if comparison else [],
            "unassigned_tasks": list(comparison.unassigned_tasks) if comparison else [],
        }

    def compare_mitigation_alternatives(self) -> dict[str, Any]:
        baseline, reopt, comparison = self._ensure_solved()
        if reopt is None or comparison is None:
            return {
                "has_disruption": False,
                "recommendations": [],
                "message": "Supply disruption events to simulate mitigation alternatives.",
            }
        recs = MitigationRecommendationEngine().evaluate(
            baseline,
            reopt,
            comparison,
            self._config,
            run_simulations=self._run_simulations,
        )
        return {
            "has_disruption": True,
            "approval_note": "All recommendations are PENDING_APPROVAL and separate from approved actions.",
            "recommendations": [asdict(r) for r in recs],
        }
