"""Simulation-backed MitigationRecommendationEngine (zero fabricated savings)."""

from __future__ import annotations

from dataclasses import dataclass, replace

from chiller_optimizer.disruption_engine.comparator import ComparisonReport
from chiller_optimizer.disruption_engine.reoptimizer import (
    ReoptimizationResult,
    ScheduleReoptimizer,
)
from chiller_optimizer.disruption_engine.updater import OvertimeApproval
from chiller_optimizer.models import Engineer, EngineersDataset, OrdersDataset, ScheduleResult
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
        recommendations: list[MitigationRecommendation] = []
        rec_idx = 1

        # 1. Simulate approved overtime on highest-utilization engineer.
        if comparison.engineer_utilization:
            busiest = max(
                comparison.engineer_utilization,
                key=lambda row: row.utilization_after_pct,
            )
            extra_rate = 0.5
            sim_status = "NOT_SIMULATED"
            sim_obj: float | None = None
            sim_delta: float | None = None
            benefit = "Not simulated."

            if run_simulations:
                ot_state = replace(
                    state,
                    approved_overtime=state.approved_overtime
                    + (
                        OvertimeApproval(
                            engineer_id=busiest.engineer_id,
                            start_day=state.cutoff_day,
                            end_day=max(state.cutoff_day + 15, reopt.result.horizon_days),
                            extra_capacity_days=extra_rate,
                        ),
                    ),
                )
                sim_res = reoptimizer.reoptimize(baseline_result, ot_state, config)
                if sim_res.result.has_solution:
                    sim_obj = float(sim_res.result.objective_weighted_tardiness_days or 0.0)
                    sim_delta = sim_obj - base_obj
                    sim_status = f"SIMULATED_{sim_res.result.status.value}"
                    benefit = (
                        f"Weighted tardiness {base_obj:g}d -> {sim_obj:g}d "
                        f"(delta {sim_delta:+g}d)."
                    )
                else:
                    sim_status = "SIMULATED_NO_SOLUTION"
                    benefit = f"Simulation returned {sim_res.result.status.value}."

            recommendations.append(
                MitigationRecommendation(
                    recommendation_id=f"MIT-{rec_idx:03d}",
                    proposed_action=f"Approve +{extra_rate:g}d/day overtime for {busiest.engineer_id} ({busiest.name})",
                    affected_target=f"{busiest.engineer_id} ({busiest.name})",
                    reason=(
                        f"Highest post-disruption utilization ({busiest.utilization_after_pct:.1f}%)."
                    ),
                    expected_benefit=benefit,
                    potential_downside="Fatigue risk and overtime labor premium.",
                    additional_cost="UNKNOWN (no overtime rate configured)",
                    approval_required=True,
                    simulation_status=sim_status,
                    simulated_weighted_tardiness_days=sim_obj,
                    delta_vs_disruption_days=sim_delta,
                    approval_status="PENDING_APPROVAL",
                    category="OVERTIME",
                )
            )
            rec_idx += 1

        # 2. Simulate adding temporary backup capacity for the first structural bottleneck skill.
        if comparison.bottleneck_skills:
            bottleneck_skill = comparison.bottleneck_skills[0]
            sim_status = "NOT_SIMULATED"
            sim_obj = None
            sim_delta = None
            benefit = "Not simulated."

            if run_simulations:
                backup_id = f"SIM-SUB-{rec_idx}"
                backup_eng = Engineer(
                    engineer_id=backup_id,
                    name=f"Backup ({bottleneck_skill})",
                    primary_skills=(bottleneck_skill,),
                    secondary_skills=(),
                    notes="Simulated temporary backup resource.",
                )
                backup_ds = EngineersDataset(
                    secondary_skill_multiplier=state.engineers_dataset.secondary_skill_multiplier,
                    engineers=state.engineers_dataset.engineers + (backup_eng,),
                )
                sub_state = replace(state, engineers_dataset=backup_ds)
                sim_res = reoptimizer.reoptimize(baseline_result, sub_state, config)
                if sim_res.result.has_solution:
                    sim_obj = float(sim_res.result.objective_weighted_tardiness_days or 0.0)
                    sim_delta = sim_obj - base_obj
                    sim_status = f"SIMULATED_{sim_res.result.status.value}"
                    benefit = (
                        f"Weighted tardiness {base_obj:g}d -> {sim_obj:g}d "
                        f"(delta {sim_delta:+g}d)."
                    )
                else:
                    sim_status = "SIMULATED_NO_SOLUTION"
                    benefit = f"Simulation returned {sim_res.result.status.value}."

            recommendations.append(
                MitigationRecommendation(
                    recommendation_id=f"MIT-{rec_idx:03d}",
                    proposed_action=f"Add temporary subcontractor / cross-train for '{bottleneck_skill}'",
                    affected_target=f"skill:{bottleneck_skill}",
                    reason="Single-point-of-failure skill with <=1 qualified engineer.",
                    expected_benefit=benefit,
                    potential_downside="Onboarding overhead and external contractor cost.",
                    additional_cost="UNKNOWN (no subcontractor rate configured)",
                    approval_required=True,
                    simulation_status=sim_status,
                    simulated_weighted_tardiness_days=sim_obj,
                    delta_vs_disruption_days=sim_delta,
                    approval_status="PENDING_APPROVAL",
                    category="SUBCONTRACTING",
                )
            )
            rec_idx += 1

        # 2b. Engineer reassignment check on largest tardy order's multi-option task.
        tardy_orders_for_reassign = [
            s
            for s in reopt.result.order_summaries
            if s.tardiness_days > 0 and s.order_id not in state.cancelled_order_ids
        ]
        if tardy_orders_for_reassign:
            worst_ord_sum = max(tardy_orders_for_reassign, key=lambda s: s.weighted_tardiness_days)
            order_obj = next(
                (o for o in state.orders_dataset.orders if o.order_id == worst_ord_sum.order_id),
                None,
            )
            if order_obj is not None:
                from chiller_optimizer.eligibility import get_eligible_engineers
                from chiller_optimizer.models import CANONICAL_SKILLS

                for skill in CANONICAL_SKILLS:
                    eligible = get_eligible_engineers(order_obj, skill, state.engineers_dataset)
                    if len(eligible) >= 2:
                        alt_ids = ", ".join(d.engineer_id for d in eligible)
                        recommendations.append(
                            MitigationRecommendation(
                                recommendation_id=f"MIT-{rec_idx:03d}",
                                proposed_action=(
                                    f"Review eligible reassignment options for "
                                    f"{worst_ord_sum.order_id}/{skill}"
                                ),
                                affected_target=f"{worst_ord_sum.order_id}/{skill}",
                                reason=f"Multiple eligible engineers exist ({alt_ids}).",
                                expected_benefit="Already optimized within current CP-SAT solve (delta +0d unless constraints change).",
                                potential_downside="Using a secondary skill incurs multiplier penalty.",
                                additional_cost="0 (internal reallocation)",
                                approval_required=True,
                                simulation_status=f"SIMULATED_{reopt.result.status.value}",
                                simulated_weighted_tardiness_days=base_obj,
                                delta_vs_disruption_days=0.0,
                                approval_status="PENDING_APPROVAL",
                                category="REASSIGNMENT",
                            )
                        )
                        rec_idx += 1
                        break

        # 2c. Cross-training simulation on a non-qualified engineer for the bottleneck skill.
        if comparison.bottleneck_skills:
            b_skill = comparison.bottleneck_skills[0]
            candidate = next(
                (
                    eng
                    for eng in state.engineers_dataset.engineers
                    if b_skill not in eng.primary_skills and b_skill not in eng.secondary_skills
                ),
                None,
            )
            if candidate is not None:
                sim_status = "NOT_SIMULATED"
                sim_obj = None
                sim_delta = None
                benefit = "Not simulated."
                if run_simulations:
                    updated_engs = tuple(
                        replace(eng, secondary_skills=eng.secondary_skills + (b_skill,))
                        if eng.engineer_id == candidate.engineer_id
                        else eng
                        for eng in state.engineers_dataset.engineers
                    )
                    ct_state = replace(
                        state,
                        engineers_dataset=EngineersDataset(
                            secondary_skill_multiplier=state.engineers_dataset.secondary_skill_multiplier,
                            engineers=updated_engs,
                        ),
                    )
                    sim_res = reoptimizer.reoptimize(baseline_result, ct_state, config)
                    if sim_res.result.has_solution:
                        sim_obj = float(sim_res.result.objective_weighted_tardiness_days or 0.0)
                        sim_delta = sim_obj - base_obj
                        sim_status = f"SIMULATED_{sim_res.result.status.value}"
                        benefit = (
                            f"Weighted tardiness {base_obj:g}d -> {sim_obj:g}d "
                            f"(delta {sim_delta:+g}d)."
                        )
                    else:
                        sim_status = "SIMULATED_NO_SOLUTION"
                        benefit = f"Simulation returned {sim_res.result.status.value}."

                recommendations.append(
                    MitigationRecommendation(
                        recommendation_id=f"MIT-{rec_idx:03d}",
                        proposed_action=(
                            f"Cross-train {candidate.engineer_id} ({candidate.name}) "
                            f"in '{b_skill}' (secondary skill)"
                        ),
                        affected_target=f"{candidate.engineer_id} -> {b_skill}",
                        reason=f"Removes single-point-of-failure dependency on '{b_skill}'.",
                        expected_benefit=benefit,
                        potential_downside="Training lead time and secondary-skill speed penalty.",
                        additional_cost="UNKNOWN (no training cost configured)",
                        approval_required=True,
                        simulation_status=sim_status,
                        simulated_weighted_tardiness_days=sim_obj,
                        delta_vs_disruption_days=sim_delta,
                        approval_status="PENDING_APPROVAL",
                        category="CROSS_TRAINING",
                    )
                )
                rec_idx += 1

        # 3. Simulate negotiating +2 working days on the highest-weighted tardy order.
        tardy_orders = [
            s
            for s in reopt.result.order_summaries
            if s.tardiness_days > 0 and s.order_id not in state.cancelled_order_ids
        ]
        if tardy_orders:
            worst = max(tardy_orders, key=lambda s: s.weighted_tardiness_days)
            shift_days = 2
            new_due = worst.due_day + shift_days
            sim_status = "NOT_SIMULATED"
            sim_obj = None
            sim_delta = None
            benefit = "Not simulated."

            if run_simulations:
                updated_orders = tuple(
                    replace(o, due_day=new_due) if o.order_id == worst.order_id else o
                    for o in state.orders_dataset.orders
                )
                due_state = replace(
                    state,
                    orders_dataset=OrdersDataset(
                        scenario=state.orders_dataset.scenario,
                        start_day=state.orders_dataset.start_day,
                        orders=updated_orders,
                    ),
                )
                sim_res = reoptimizer.reoptimize(baseline_result, due_state, config)
                if sim_res.result.has_solution:
                    sim_obj = float(sim_res.result.objective_weighted_tardiness_days or 0.0)
                    sim_delta = sim_obj - base_obj
                    sim_status = f"SIMULATED_{sim_res.result.status.value}"
                    benefit = (
                        f"Weighted tardiness {base_obj:g}d -> {sim_obj:g}d "
                        f"(delta {sim_delta:+g}d)."
                    )
                else:
                    sim_status = "SIMULATED_NO_SOLUTION"
                    benefit = f"Simulation returned {sim_res.result.status.value}."

            recommendations.append(
                MitigationRecommendation(
                    recommendation_id=f"MIT-{rec_idx:03d}",
                    proposed_action=(
                        f"Negotiate due-date extension on {worst.order_id} "
                        f"(Day {worst.due_day} -> Day {new_due})"
                    ),
                    affected_target=worst.order_id,
                    reason=(
                        f"Largest weighted tardiness contributor "
                        f"({worst.weighted_tardiness_days:g}d weighted, weight={worst.priority_weight})."
                    ),
                    expected_benefit=benefit,
                    potential_downside="Requires explicit customer agreement; not automatic.",
                    additional_cost="0 (commercial negotiation)",
                    approval_required=True,
                    simulation_status=sim_status,
                    simulated_weighted_tardiness_days=sim_obj,
                    delta_vs_disruption_days=sim_delta,
                    approval_status="PENDING_APPROVAL",
                    category="DUE_DATE",
                )
            )

        return tuple(recommendations)
