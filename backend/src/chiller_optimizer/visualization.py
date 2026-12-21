"""Interactive Plotly Gantt chart generation for solver schedules."""

from __future__ import annotations

from pathlib import Path

import plotly.graph_objects as go

from chiller_optimizer.models import (
    EngineersDataset,
    LeaveWindow,
    OrdersDataset,
    ScheduleResult,
)

ORDER_COLORS: tuple[str, ...] = (
    "#2563EB",  # Blue
    "#059669",  # Emerald
    "#DC2626",  # Red
    "#7C3AED",  # Violet
    "#D97706",  # Amber
    "#0891B2",  # Cyan
)


def export_gantt_html(
    result: ScheduleResult,
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    output_path: Path,
    *,
    title: str | None = None,
    leave_windows: tuple[LeaveWindow, ...] = (),
    replan_boundary_day: float | None = None,
) -> Path:
    """Render an engineer-by-day horizontal Gantt chart to standalone HTML."""
    if not result.has_solution:
        raise ValueError(
            f"Cannot render Gantt chart for non-solution status '{result.status.value}'."
        )

    engineer_labels = {
        eng.engineer_id: f"{eng.engineer_id} - {eng.name}"
        for eng in engineers_dataset.engineers
    }
    order_meta = {order.order_id: order for order in orders_dataset.orders}
    color_map = {
        order.order_id: ORDER_COLORS[i % len(ORDER_COLORS)]
        for i, order in enumerate(orders_dataset.orders)
    }

    fig = go.Figure()
    seen_legend: set[str] = set()

    for task in result.tasks:
        eng_label = engineer_labels.get(task.assigned_engineer, task.assigned_engineer)
        order = order_meta.get(task.order_id)
        due_day = order.due_day if order else "?"
        skill_tier = (
            f"Secondary ({engineers_dataset.secondary_skill_multiplier:g}x)"
            if task.is_secondary_skill
            else "Primary (1.0x)"
        )
        show_legend = task.order_id not in seen_legend
        seen_legend.add(task.order_id)

        hover_text = (
            f"<b>{task.order_id}</b> — {task.task_name}<br>"
            f"Engineer: {eng_label}<br>"
            f"Window: Day {task.start_day:g} to {task.end_day:g} ({task.duration_days:g}d)<br>"
            f"Skill: {skill_tier}<br>"
            f"Order Due Day: {due_day}"
        )

        fig.add_trace(
            go.Bar(
                x=[task.duration_days],
                y=[eng_label],
                base=[task.start_day],
                orientation="h",
                name=task.order_id,
                legendgroup=task.order_id,
                showlegend=show_legend,
                marker_color=color_map.get(task.order_id, "#4B5563"),
                marker_line_color="white",
                marker_line_width=1,
                hovertemplate=f"{hover_text}<extra></extra>",
                text=f"{task.order_id}: {task.task_name.split()[0]}",
                textposition="inside",
                insidetextanchor="middle",
            )
        )

    for leave in leave_windows:
        eng_label = engineer_labels.get(leave.engineer_id, leave.engineer_id)
        leave_start = float(leave.start_day - 1)
        leave_duration = float(leave.end_day - leave.start_day + 1)
        fig.add_trace(
            go.Bar(
                x=[leave_duration],
                y=[eng_label],
                base=[leave_start],
                orientation="h",
                name="Leave",
                legendgroup="leave",
                showlegend=False,
                marker_color="rgba(239, 68, 68, 0.28)",
                marker_line_color="rgba(220, 38, 38, 0.8)",
                marker_line_width=1.5,
                hovertemplate=(
                    f"<b>Leave</b> — {eng_label}<br>"
                    f"Days {leave.start_day}–{leave.end_day} ({leave.reason})<extra></extra>"
                ),
                text=f"LEAVE ({leave.reason})" if leave.reason else "LEAVE",
                textposition="inside",
                insidetextanchor="middle",
            )
        )

    if replan_boundary_day is not None:
        fig.add_vline(
            x=replan_boundary_day,
            line_dash="dash",
            line_color="#111827",
            line_width=2,
            annotation_text=f"Replan Start (Day {replan_boundary_day + 1:g})",
            annotation_position="top right",
        )

    chart_title = title or (
        f"Chiller Engineering Schedule — {result.scenario.title()} "
        f"({result.status.value}, Weighted Tardiness = "
        f"{result.objective_weighted_tardiness_days:g}d)"
    )

    ordered_y = [
        engineer_labels[eng.engineer_id] for eng in reversed(engineers_dataset.engineers)
    ]
    fig.update_layout(
        title=chart_title,
        barmode="overlay",
        xaxis_title="Working Days Elapsed (half-open [Start_Day, End_Day))",
        yaxis_title="Engineer",
        yaxis={"categoryorder": "array", "categoryarray": ordered_y},
        xaxis={"dtick": 1, "gridcolor": "#E5E7EB"},
        legend_title="Order ID",
        template="plotly_white",
        height=500,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.write_html(output_path, include_plotlyjs="cdn")
    return output_path
