"""Simulation-backed MitigationRecommendationEngine (zero fabricated savings)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

from chiller_optimizer.bottleneck import WHAT_IF_THREADS
from chiller_optimizer.disruption_engine.comparator import ComparisonReport
from chiller_optimizer.disruption_engine.reoptimizer import (
    ReoptimizationResult,
    ScheduleReoptimizer,
)
from chiller_optimizer.disruption_engine.updater import OvertimeApproval, PlanningState
from chiller_optimizer.eligibility import get_eligible_engineers
from chiller_optimizer.models import CANONICAL_SKILLS, Engineer, ScheduleResult
from chiller_optimizer.scheduler import SolverConfig


@dataclass(frozen=True)
class MitigationRecommendation:
    """One data-driven, optionally simulated management mitigation recommendation."""

    recommendation_id: str
    proposed_action: str
    affected_target: str
    reason: str
    expected_benefit: str
    potential_downside: str
    additional_cost: str
    approval_required: bool
    simulation_status: str  # "SIMULATED_OPTIMAL", "SIMULATED_FEASIBLE", "SIMULATED_NO_SOLUTION", "NOT_SIMULATED"
    simulated_weighted_tardiness_days: float | None
    delta_vs_disruption_days: float | None
    approval_status: str = "PENDING_APPROVAL"  # Always separate from approved actions
    category: str = "GENERAL"  # REASSIGNMENT, OVERTIME, SUBCONTRACTING, CROSS_TRAINING, DUE_DATE


@dataclass(frozen=True)
class _Simulation:
    """Outcome of one what-if solve (or a placeholder when it was not run)."""

    status: str
    objective: float | None
    delta: float | None
    benefit: str

    @property
    def sort_key(self) -> float:
        """Lower is better; options without a schedule sort last."""
        return self.objective if self.objective is not None else float("inf")


class MitigationRecommendationEngine:
    """Evaluates candidate mitigations via actual CP-SAT re-optimization runs.

    Never invents numerical savings: every reported improvement comes from an
    executed solver simulation, or is explicitly labeled ``NOT_SIMULATED``.
    """

    def evaluate(
        self,
        baseline_result: ScheduleResult,
        reopt: ReoptimizationResult,
        comparison: ComparisonReport,
        config: SolverConfig | None = None,
        *,
        run_simulations: bool = True,
    ) -> tuple[MitigationRecommendation, ...]:
        if not reopt.result.has_solution:
            return (
                MitigationRecommendation(
                    recommendation_id="MIT-001",
                    proposed_action="Expand capacity or relax constraints",
                    affected_target=f"scenario:{reopt.scenario_id}",
                    reason=(
                        f"Current re-optimization returned non-solution status "
                        f"'{reopt.result.status.value}'."
                    ),
                    expected_benefit="UNKNOWN (no valid no-mitigation schedule to compare against).",
                    potential_downside="Requires additional cost, overtime, or revised dates.",
                    additional_cost="UNKNOWN",
                    approval_required=True,
                    simulation_status="NOT_SIMULATED",
                    simulated_weighted_tardiness_days=None,
                    delta_vs_disruption_days=None,
                ),
            )

        state = reopt.state
        base_obj = float(reopt.result.objective_weighted_tardiness_days or 0.0)
        reoptimizer = ScheduleReoptimizer()
        # Idle-gap removal does not change the objective, so simulations skip it.
        sim_config = replace(config or SolverConfig(), remove_idle_gaps=False)
        recommendations: list[MitigationRecommendation] = []

        def simulate(sim_state: PlanningState) -> _Simulation:
            if not run_simulations:
                return _Simulation("NOT_SIMULATED", None, None, "Not simulated.")
            result = reoptimizer.reoptimize(baseline_result, sim_state, sim_config).result
            if not result.has_solution:
                return _Simulation(
                    "SIMULATED_NO_SOLUTION",
                    None,
                    None,
                    f"Simulation returned {result.status.value}.",
                )
            obj = float(result.objective_weighted_tardiness_days or 0.0)
            delta = obj - base_obj
            return _Simulation(
                f"SIMULATED_{result.status.value}",
                obj,
                delta,
                f"Weighted tardiness {base_obj:g}d -> {obj:g}d (delta {delta:+g}d).",
            )

        def simulate_all(states: list[PlanningState]) -> list[_Simulation]:
            with ThreadPoolExecutor(max_workers=WHAT_IF_THREADS) as pool:
                return list(pool.map(simulate, states))

        def add(
            sim: _Simulation,
            *,
            category: str,
            action: str,
            target: str,
            reason: str,
            downside: str,
            cost: str,
        ) -> None:
            recommendations.append(
                MitigationRecommendation(
                    recommendation_id="",
                    proposed_action=action,
                    affected_target=target,
                    reason=reason,
                    expected_benefit=sim.benefit,
                    potential_downside=downside,
                    additional_cost=cost,
                    approval_required=True,
                    simulation_status=sim.status,
                    simulated_weighted_tardiness_days=sim.objective,
                    delta_vs_disruption_days=sim.delta,
                    category=category,
                )
            )

        engineers = state.engineers_dataset.engineers

        # 1. Overtime: try every engineer and keep the most effective one.
        extra_rate = 0.5
        utilization = {r.engineer_id: r.utilization_after_pct for r in comparison.engineer_utilization}
        overtime_pool = sorted(
            engineers, key=lambda e: -utilization.get(e.engineer_id, 0.0)
        )
        overtime_states = [
            replace(
                state,
                approved_overtime=state.approved_overtime
                + (
                    OvertimeApproval(
                        engineer_id=eng.engineer_id,
                        start_day=state.cutoff_day,
                        end_day=max(state.cutoff_day + 15, reopt.result.horizon_days),
                        extra_capacity_days=extra_rate,
                    ),
                ),
            )
            for eng in overtime_pool
        ]
        overtime_sims = list(zip(overtime_pool, simulate_all(overtime_states), strict=True))
        if overtime_sims:
            eng, sim = min(overtime_sims, key=lambda item: item[1].sort_key)
            add(
                sim,
                category="OVERTIME",
                action=f"Approve +{extra_rate:g}d/day overtime for {eng.engineer_id} ({eng.name})",
                target=f"{eng.engineer_id} ({eng.name})",
                reason=(
                    "Largest simulated gain among all engineers."
                    if run_simulations
                    else "Highest post-disruption utilization "
                    f"({utilization.get(eng.engineer_id, 0.0):.1f}%)."
                ),
                downside=(
                    "Fatigue risk and overtime premium. The simulation assumes half a day extra "
                    "every day on all remaining tasks of this engineer, so it is an upper bound."
                ),
                cost="UNKNOWN (no overtime rate configured)",
            )

        # 2. Backup / subcontractor: try every skill, report the best one plus every
        #    single-point-of-failure skill (even when its gain today is zero).
        single_points: dict[str, list[str]] = {}
        for point in comparison.single_point_tasks:
            single_points.setdefault(point.skill, []).append(point.order_id)
        skill_pool = sorted(
            CANONICAL_SKILLS, key=lambda s: s not in comparison.bottleneck_skills
        )
        backup_states = [
            replace(
                state,
                engineers_dataset=replace(
                    state.engineers_dataset,
                    engineers=engineers
                    + (
                        Engineer(
                            engineer_id="SIM-BACKUP",
                            name=f"Backup ({skill})",
                            primary_skills=(skill,),
                            secondary_skills=(),
                            notes="Simulated temporary backup resource.",
                        ),
                    ),
                ),
            )
            for skill in skill_pool
        ]
        backup_sims = dict(zip(skill_pool, simulate_all(backup_states), strict=True))
        best_skill = min(skill_pool, key=lambda s: backup_sims[s].sort_key)
        for skill in skill_pool:
            if skill != best_skill and skill not in comparison.bottleneck_skills:
                continue
            reasons = []
            if skill == best_skill and run_simulations:
                reasons.append("Largest simulated gain among all skills.")
            if skill in single_points:
                reasons.append(
                    f"Only one engineer is eligible for {', '.join(single_points[skill])}."
                )
            add(
                backup_sims[skill],
                category="SUBCONTRACTING",
                action=f"Add temporary subcontractor / backup for '{skill}'",
                target=f"skill:{skill}",
                reason=" ".join(reasons) or "Skill with at most one qualified engineer.",
                downside="Onboarding overhead and external contractor cost.",
                cost="UNKNOWN (no subcontractor rate configured)",
            )

        # 3. Cross-training: teach the most valuable skill to an existing engineer who
        #    lacks it, or lift the chiller-size limit of one who has it partially.
        #    Engineers who are the only cover for another skill are not candidates.
        sole_cover = {
            p.only_engineer_id for p in comparison.single_point_tasks if p.skill != best_skill
        }
        candidates: list[tuple[Engineer, bool]] = []
        training_states: list[PlanningState] = []
        for eng in engineers:
            has_skill = best_skill in eng.primary_skills + eng.secondary_skills
            size_limited = best_skill in eng.max_capacity_tr_by_skill
            if eng.engineer_id in sole_cover or (has_skill and not size_limited):
                continue
            trained = replace(
                eng,
                secondary_skills=(
                    eng.secondary_skills if has_skill else eng.secondary_skills + (best_skill,)
                ),
                max_capacity_tr_by_skill={
                    s: tr for s, tr in eng.max_capacity_tr_by_skill.items() if s != best_skill
                },
            )
            team = tuple(trained if e.engineer_id == eng.engineer_id else e for e in engineers)
            candidates.append((eng, has_skill))
            training_states.append(
                replace(state, engineers_dataset=replace(state.engineers_dataset, engineers=team))
            )
        training_sims = [
            (eng, has_skill, sim)
            for (eng, has_skill), sim in zip(
                candidates, simulate_all(training_states), strict=True
            )
        ]
        if training_sims:
            eng, has_skill, sim = min(training_sims, key=lambda item: item[2].sort_key)
            scope = " for all chiller sizes" if has_skill else " (secondary skill)"
            add(
                sim,
                category="CROSS_TRAINING",
                action=f"Cross-train {eng.engineer_id} ({eng.name}) in '{best_skill}'{scope}",
                target=f"{eng.engineer_id} -> {best_skill}",
                reason=f"Reduces dependency on the current '{best_skill}' engineers.",
                downside=(
                    "Training takes time; the simulation assumes the skill is usable from "
                    "the replan day, so treat this as a longer-term measure."
                ),
                cost="UNKNOWN (no training cost configured)",
            )

        # 4. Reassignment and due-date options for the worst tardy order.
        tardy_orders = [
            s
            for s in reopt.result.order_summaries
            if s.tardiness_days > 0 and s.order_id not in state.cancelled_order_ids
        ]
        if tardy_orders:
            worst = max(tardy_orders, key=lambda s: s.weighted_tardiness_days)
            order = next(
                o for o in state.orders_dataset.orders if o.order_id == worst.order_id
            )

            for skill in CANONICAL_SKILLS:
                eligible = get_eligible_engineers(order, skill, state.engineers_dataset)
                if len(eligible) < 2:
                    continue
                # The re-optimization already searched every eligible reassignment, so its
                # own result is the simulation for this option.
                add(
                    _Simulation(
                        f"SIMULATED_{reopt.result.status.value}",
                        base_obj,
                        0.0,
                        "Already optimized in the current CP-SAT solve (delta +0d).",
                    )
                    if run_simulations
                    else _Simulation("NOT_SIMULATED", None, None, "Not simulated."),
                    category="REASSIGNMENT",
                    action=f"Review reassignment options for {worst.order_id}/{skill}",
                    target=f"{worst.order_id}/{skill}",
                    reason=(
                        "Multiple eligible engineers exist "
                        f"({', '.join(d.engineer_id for d in eligible)})."
                    ),
                    downside="Using a secondary skill incurs the duration multiplier.",
                    cost="0 (internal reallocation)",
                )
                break

            new_due = worst.due_day + 2
            updated_orders = tuple(
                replace(o, due_day=new_due) if o.order_id == worst.order_id else o
                for o in state.orders_dataset.orders
            )
            add(
                simulate(
                    replace(
                        state,
                        orders_dataset=replace(state.orders_dataset, orders=updated_orders),
                    )
                ),
                category="DUE_DATE",
                action=(
                    f"Negotiate due-date extension on {worst.order_id} "
                    f"(Day {worst.due_day} -> Day {new_due})"
                ),
                target=worst.order_id,
                reason=(
                    "Largest weighted tardiness contributor "
                    f"({worst.weighted_tardiness_days:g}d weighted, "
                    f"weight={worst.priority_weight})."
                ),
                downside=(
                    "Requires customer agreement. The order still finishes on the same day; "
                    "only the measured lateness changes."
                ),
                cost="0 (commercial negotiation)",
            )

        # Most effective option first; ids follow the displayed order.
        recommendations.sort(
            key=lambda r: (
                r.delta_vs_disruption_days if r.delta_vs_disruption_days is not None else 0.0
            )
        )
        recommendations = [
            replace(rec, recommendation_id=f"MIT-{i:03d}")
            for i, rec in enumerate(recommendations, start=1)
        ]

        return tuple(recommendations)
