"""Gantt charts for solver schedules: interactive HTML (Plotly) and static PNG (matplotlib)."""

from __future__ import annotations

from pathlib import Path

import plotly.graph_objects as go
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Patch

from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    EngineersDataset,
    LeaveWindow,
    OrdersDataset,
    ScheduledTask,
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


_PHASE_LABELS: dict[str, str] = dict(
    zip(CANONICAL_SKILLS, ("Thermal", "CAD", "Piping", "Elec", "2D"), strict=True)
)


def export_gantt_png(
    result: ScheduleResult,
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    output_path: Path,
    *,
    title: str,
    leave_windows: tuple[LeaveWindow, ...] = (),
    replan_boundary_day: float | None = None,
    interrupted: tuple[ScheduledTask, ...] = (),
) -> Path:
    """Render the engineer-by-day Gantt chart to a static PNG image.

    ``interrupted`` holds work done before the replan on tasks that were stopped.
    """
    if not result.has_solution:
        raise ValueError(
            f"Cannot render Gantt chart for non-solution status '{result.status.value}'."
        )

    colors = {
        o.order_id: ORDER_COLORS[i % len(ORDER_COLORS)]
        for i, o in enumerate(orders_dataset.orders)
    }
    completion = {s.order_id: s for s in result.order_summaries}
    rows = {e.engineer_id: i for i, e in enumerate(engineers_dataset.engineers)}
    last_day = int(max(t.end_day for t in result.tasks) + 0.999)

    fig = Figure(figsize=(15, 6.2), dpi=130)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot()

    for task in result.tasks:
        y = rows[task.assigned_engineer]
        ax.barh(
            y,
            task.duration_days,
            left=task.start_day,
            height=0.62,
            color=colors[task.order_id],
            edgecolor="white",
            linewidth=1.5,
            hatch="///" if task.is_secondary_skill else None,
        )
        ax.text(
            task.start_day + task.duration_days / 2,
            y,
            f"{task.order_id.removeprefix('ORD-')}\n{_PHASE_LABELS[task.task_name]}",
            ha="center",
            va="center",
            color="white",
            fontsize=8.5,
            fontweight="bold",
            bbox={"facecolor": colors[task.order_id], "edgecolor": "none", "pad": 0.8},
        )

    for task in interrupted:
        y = rows[task.assigned_engineer]
        ax.barh(
            y,
            task.duration_days,
            left=task.start_day,
            height=0.62,
            color="white",
            edgecolor=colors[task.order_id],
            linestyle=":",
            linewidth=1.5,
        )
        ax.text(
            task.start_day + task.duration_days / 2,
            y,
            f"{task.order_id.removeprefix('ORD-')}\nstarted",
            ha="center",
            va="center",
            color=colors[task.order_id],
            fontsize=8.5,
        )

    for leave in leave_windows:
        if leave.engineer_id not in rows:
            continue
        width = leave.end_day - leave.start_day + 1
        ax.barh(
            rows[leave.engineer_id],
            width,
            left=leave.start_day - 1,
            height=0.62,
            color="#E2E8F0",
            edgecolor="#475569",
            linestyle="--",
        )
        ax.text(
            leave.start_day - 1 + width / 2,
            rows[leave.engineer_id],
            "On leave",
            ha="center",
            va="center",
            color="#334155",
            fontsize=9,
        )

    if replan_boundary_day is not None:
        ax.axvline(replan_boundary_day, color="#0F172A", linestyle="--", linewidth=1.5)
        ax.text(
            replan_boundary_day + 0.08,
            -0.62,
            f"Replan (Day {replan_boundary_day + 1:g} morning)",
            fontsize=9,
            va="center",
        )

    handles = []
    for order in orders_dataset.orders:
        summary = completion.get(order.order_id)
        if summary is None:
            continue
        late = f"{summary.tardiness_days:g}d late" if summary.tardiness_days else "on time"
        handles.append(
            Patch(
                color=colors[order.order_id],
                label=f"{order.order_id}: due {order.due_day}, done "
                f"{summary.completion_day:g} ({late})",
            )
        )
    handles.append(
        Patch(facecolor="#94A3B8", edgecolor="white", hatch="///", label="Secondary skill (slower)")
    )
    ax.legend(
        handles=handles,
        loc="upper center",
        bbox_to_anchor=(0.5, -0.1),
        ncols=3,
        frameon=False,
        fontsize=9,
    )

    ax.set_yticks(
        list(rows.values()),
        [f"{e.engineer_id} {e.name}" for e in engineers_dataset.engineers],
    )
    ax.set_ylim(len(rows) - 0.4, -0.85)
    ax.set_xlim(0, last_day)
    ax.set_xticks(range(last_day + 1), [""] * (last_day + 1))
    ax.set_xticks(
        [d + 0.5 for d in range(last_day)],
        [str(d + 1) for d in range(last_day)],
        minor=True,
    )
    ax.tick_params(axis="x", which="minor", length=0)
    ax.set_xlabel("Working day")
    ax.grid(axis="x", which="major", color="#E2E8F0")
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.set_title(
        f"{title} | {result.status.value} | weighted tardiness "
        f"{result.objective_weighted_tardiness_days:g} days",
        loc="left",
        fontweight="bold",
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, bbox_inches="tight")
    return output_path
