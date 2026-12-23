"""DisruptionReportGenerator producing Markdown impact and recommendation reports."""

from __future__ import annotations

from pathlib import Path

from chiller_optimizer.bottleneck import BottleneckRow, describe_single_points
from chiller_optimizer.disruption_engine.comparator import ComparisonReport
from chiller_optimizer.disruption_engine.impact import ImpactReport
from chiller_optimizer.disruption_engine.mitigations import MitigationRecommendation
from chiller_optimizer.disruption_engine.reoptimizer import ReoptimizationResult


def bottleneck_table_lines(ranking: tuple[BottleneckRow, ...]) -> list[str]:
    """Render the what-if bottleneck ranking as Markdown lines (empty if not run)."""
    if not ranking:
        return []
    return [
        "## Bottleneck Ranking (What If We Had One More?)",
        "| Extra engineer like | Weighted tardiness | Improvement |",
        "|---|---:|---:|",
        *(
            f"| {r.engineer_id} ({r.name}) | {r.weighted_tardiness_with_extra:g}d | "
            f"{r.improvement_days:g}d |"
            for r in ranking
        ),
        "",
    ]


class DisruptionReportGenerator:
    """Writes data-driven impact and mitigation recommendation Markdown reports."""

    def export_impact_report_md(
        self,
        impact: ImpactReport,
        comparison: ComparisonReport,
        reopt: ReoptimizationResult,
        output_path: Path,
        *,
        bottleneck_ranking: tuple[BottleneckRow, ...] = (),
    ) -> Path:
        t_after = (
            f"{comparison.weighted_tardiness_after:g}d"
            if comparison.weighted_tardiness_after is not None
            else "N/A"
        )
        t_delta = (
            f"{comparison.weighted_tardiness_delta:+g}d"
            if comparison.weighted_tardiness_delta is not None
            else "N/A"
        )

        lines = [
            f"# Disruption Impact Report — `{impact.scenario_id}`",
            "",
            "## Summary",
            f"- **Solver status:** `{comparison.solver_status}`",
            f"- **Cutoff day:** Day {impact.cutoff_day}",
            f"- **Weighted tardiness:** `{comparison.weighted_tardiness_before:g}d` → **`{t_after}`** (delta: **`{t_delta}`**)",
            f"- **Orders:** {comparison.orders_delayed_count} delayed, "
            f"{comparison.orders_improved_count} improved, "
            f"{comparison.orders_unchanged_count} unchanged, "
            f"{comparison.new_orders_count} new",
            f"- **Frozen tasks:** {impact.frozen_completed_count} completed, "
            f"{impact.frozen_in_progress_count} in-progress retained, "
            f"{impact.released_in_progress_count} released",
            "",
            "## Affected Entities",
            f"- **Engineers:** {', '.join(impact.affected_engineers) or 'None'}",
            f"- **Orders:** {', '.join(impact.affected_orders) or 'None'}",
            f"- **Cancelled orders:** {', '.join(impact.cancelled_orders) or 'None'}",
            f"- **Structural bottleneck skills:** {', '.join(comparison.bottleneck_skills) or 'None'}",
            f"- **Unassigned tasks:** {len(comparison.unassigned_tasks)}",
            "",
            "## Single Points of Failure",
            *(
                [f"- {line}" for line in describe_single_points(comparison.single_point_tasks)]
                or ["- None"]
            ),
            "",
            *bottleneck_table_lines(bottleneck_ranking),
            "## Engineer Utilization (Excluding Leave)",
            "| Engineer | Name | Baseline Days | Baseline Available | Disruption Days | Disruption Available | Util Before | Util After |",
            "|---|---|---:|---:|---:|---:|---:|---:|",
        ]
        for row in comparison.engineer_utilization:
            lines.append(
                f"| {row.engineer_id} | {row.name} | {row.baseline_assigned_days:g} | "
                f"{row.baseline_available_days:g} | "
                f"{row.disruption_assigned_days:g} | {row.available_days:g} | "
                f"{row.utilization_before_pct:.1f}% | {row.utilization_after_pct:.1f}% |"
            )

        if comparison.order_comparisons:
            lines.extend(
                [
                    "",
                    "## Order Comparison",
                    "| Order | Priority | Due | Baseline Done | Disruption Done | Slippage | Status |",
                    "|---|---:|---:|---:|---:|---:|---|",
                ]
            )
            for c in comparison.order_comparisons:
                b_done = f"{c.baseline_completion_day:g}" if c.baseline_completion_day is not None else "—"
                slip = f"{c.slippage_days:+g}d" if c.slippage_days is not None else "—"
                lines.append(
                    f"| {c.order_id} | {c.priority_weight} | {c.due_day} | "
                    f"{b_done} | {c.disruption_completion_day:g} | {slip} | {c.status} |"
                )

        if reopt.state.resource_costs_per_day:
            lines.extend(["", "## Configured External Resource Rates"])
            for res_id, rate in sorted(reopt.state.resource_costs_per_day.items()):
                lines.append(f"- **{res_id}**: {rate:g} / day")

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return output_path

    def export_recommendations_md(
        self,
        scenario_id: str,
        recommendations: tuple[MitigationRecommendation, ...],
        output_path: Path,
    ) -> Path:
        lines = [
            f"# Management Mitigation Recommendations — `{scenario_id}`",
            "",
            "> All numerical benefits below come from executed CP-SAT simulations. "
            "Unevaluated options are explicitly marked `NOT_SIMULATED`.",
            "",
        ]
        for rec in recommendations:
            lines.extend(
                [
                    f"## {rec.recommendation_id}: {rec.proposed_action}",
                    f"- **Affected target:** {rec.affected_target}",
                    f"- **Reason:** {rec.reason}",
                    f"- **Expected benefit:** {rec.expected_benefit}",
                    f"- **Potential downside:** {rec.potential_downside}",
                    f"- **Additional cost:** {rec.additional_cost}",
                    f"- **Approval required:** {'Yes' if rec.approval_required else 'No'}",
                    f"- **Simulation status:** `{rec.simulation_status}`",
                    "",
                ]
            )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return output_path
