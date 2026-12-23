"""Schedule CSV/JSON export and independent output validation."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from chiller_optimizer.duration import coordinate_to_ticks, ticks_to_days
from chiller_optimizer.eligibility import evaluate_eligibility
from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    TICKS_PER_DAY,
    EngineersDataset,
    LeaveWindow,
    OrdersDataset,
    ScheduledTask,
    ScheduleResult,
)

SCHEDULE_CSV_COLUMNS: tuple[str, ...] = (
    "Order_ID",
    "Task_Name",
    "Assigned_Engineer",
    "Start_Day",
    "End_Day",
    "Duration_Days",
    "Is_Secondary_Skill",
)


@dataclass(frozen=True)
class ValidationReport:
    """Result of independently validating an exported schedule CSV."""

    valid: bool
    errors: tuple[str, ...]
    row_count: int
    recomputed_weighted_tardiness_days: float


def schedule_to_dataframe(result: ScheduleResult) -> pd.DataFrame:
    """Convert a solved ``ScheduleResult`` into the exact required CSV DataFrame."""
    if not result.has_solution:
        raise ValueError(
            f"Cannot export schedule with non-solution status '{result.status.value}'."
        )

    rows = [
        {
            "Order_ID": task.order_id,
            "Task_Name": task.task_name,
            "Assigned_Engineer": task.assigned_engineer,
            "Start_Day": task.start_day,
            "End_Day": task.end_day,
            "Duration_Days": task.duration_days,
            "Is_Secondary_Skill": task.is_secondary_skill,
        }
        for task in result.tasks
    ]
    return pd.DataFrame(rows, columns=list(SCHEDULE_CSV_COLUMNS))


def export_schedule_csv(result: ScheduleResult, output_path: Path) -> Path:
    """Write a solved schedule to CSV using the exact required column schema."""
    df = schedule_to_dataframe(result)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(output_path, index=False)
    return output_path


def export_schedule_metadata(
    result: ScheduleResult,
    output_path: Path,
    *,
    analytics: dict[str, Any] | None = None,
) -> Path:
    """Write solver status, objective value, and order summaries to JSON."""
    payload = {
        "scenario": result.scenario,
        "status": result.status.value,
        "horizon_days": result.horizon_days,
        "time_limit_seconds": result.time_limit_seconds,
        "random_seed": result.random_seed,
        "wall_time_seconds": round(result.wall_time_seconds, 4),
        "objective_weighted_tardiness_ticks": result.objective_weighted_tardiness_ticks,
        "objective_weighted_tardiness_days": result.objective_weighted_tardiness_days,
        "message": result.message,
        "order_summaries": [asdict(summary) for summary in result.order_summaries],
    }
    if analytics is not None:
        payload["analytics"] = analytics
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return output_path


def validate_schedule_csv(
    csv_path: Path,
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    *,
    leave_windows: tuple[LeaveWindow, ...] = (),
    frozen_tasks: tuple[ScheduledTask, ...] = (),
    credited_ticks: dict[tuple[str, str, str], int] | None = None,
) -> ValidationReport:
    """Independently validate an exported schedule CSV against all hard rules.

    ``credited_ticks`` lowers the expected duration of resumed tasks.
    """
    if not csv_path.exists():
        return ValidationReport(
            valid=False,
            errors=(f"Schedule CSV not found: {csv_path}",),
            row_count=0,
            recomputed_weighted_tardiness_days=0.0,
        )

    df = pd.read_csv(csv_path)
    errors: list[str] = []

    if tuple(df.columns) != SCHEDULE_CSV_COLUMNS:
        errors.append(
            f"Invalid CSV columns {list(df.columns)}; expected {list(SCHEDULE_CSV_COLUMNS)}."
        )
        return ValidationReport(
            valid=False,
            errors=tuple(errors),
            row_count=len(df),
            recomputed_weighted_tardiness_days=0.0,
        )

    orders_by_id = {order.order_id: order for order in orders_dataset.orders}
    engineers_by_id = {eng.engineer_id: eng for eng in engineers_dataset.engineers}

    expected_pairs = {
        (order.order_id, skill)
        for order in orders_dataset.orders
        for skill in CANONICAL_SKILLS
    }
    seen_pairs: dict[tuple[str, str], tuple[int, int]] = {}
    intervals_by_engineer: dict[str, list[tuple[int, int, str, str]]] = {
        eng_id: [] for eng_id in engineers_by_id
    }

    for idx, row in df.iterrows():
        order_id = str(row["Order_ID"])
        task_name = str(row["Task_Name"])
        engineer_id = str(row["Assigned_Engineer"])
        start_day = float(row["Start_Day"])
        end_day = float(row["End_Day"])
        duration_days = float(row["Duration_Days"])
        is_secondary = bool(row["Is_Secondary_Skill"])

        pair = (order_id, task_name)
        if pair not in expected_pairs:
            errors.append(f"Row {idx}: unexpected (Order_ID, Task_Name)={pair}.")
            continue
        if pair in seen_pairs:
            errors.append(f"Row {idx}: duplicate assignment for {pair}.")
            continue

        engineer = engineers_by_id.get(engineer_id)
        if engineer is None:
            errors.append(f"Row {idx}: unknown engineer '{engineer_id}'.")
            continue

        order = orders_by_id[order_id]
        decision = evaluate_eligibility(
            order,
            task_name,
            engineer,
            secondary_multiplier=engineers_dataset.secondary_skill_multiplier,
        )
        if not decision.eligible:
            errors.append(
                f"Row {idx}: ineligible assignment {engineer_id} -> {order_id}/{task_name}: "
                f"{decision.reason_code.value}."
            )
            continue

        if is_secondary != decision.is_secondary_skill:
            errors.append(
                f"Row {idx}: Is_Secondary_Skill mismatch for {order_id}/{task_name} "
                f"(got {is_secondary}, expected {decision.is_secondary_skill})."
            )

        credit = (credited_ticks or {}).get((order_id, task_name, engineer_id), 0)
        expected_days = ticks_to_days(decision.duration_ticks - credit)
        if abs(duration_days - expected_days) > 1e-9:
            errors.append(
                f"Row {idx}: Duration_Days mismatch for {order_id}/{task_name} "
                f"(got {duration_days}, expected {expected_days})."
            )

        if abs((end_day - start_day) - duration_days) > 1e-9:
            errors.append(
                f"Row {idx}: End_Day - Start_Day != Duration_Days for {order_id}/{task_name} "
                f"({end_day} - {start_day} != {duration_days})."
            )

        start_tick = coordinate_to_ticks(start_day)
        end_tick = coordinate_to_ticks(end_day)
        seen_pairs[pair] = (start_tick, end_tick)
        intervals_by_engineer[engineer_id].append((start_tick, end_tick, order_id, task_name))

    missing_pairs = sorted(expected_pairs - set(seen_pairs.keys()))
    if missing_pairs:
        errors.append(f"Missing required task assignments: {missing_pairs}.")

    # Check strict sequential precedence per order.
    for order in orders_dataset.orders:
        for i in range(len(CANONICAL_SKILLS) - 1):
            prev_pair = (order.order_id, CANONICAL_SKILLS[i])
            next_pair = (order.order_id, CANONICAL_SKILLS[i + 1])
            if prev_pair in seen_pairs and next_pair in seen_pairs:
                prev_end = seen_pairs[prev_pair][1]
                next_start = seen_pairs[next_pair][0]
                if next_start < prev_end:
                    errors.append(
                        f"Precedence violated for {order.order_id}: "
                        f"'{CANONICAL_SKILLS[i + 1]}' starts at {ticks_to_days(next_start)} "
                        f"before '{CANONICAL_SKILLS[i]}' ends at {ticks_to_days(prev_end)}."
                    )

    # Check no engineer overlaps using half-open [start, end) intervals.
    for engineer_id, intervals in intervals_by_engineer.items():
        ordered = sorted(intervals, key=lambda item: (item[0], item[1]))
        for i in range(len(ordered) - 1):
            curr = ordered[i]
            nxt = ordered[i + 1]
            if nxt[0] < curr[1]:
                errors.append(
                    f"Engineer overlap for {engineer_id}: "
                    f"{curr[2]}/{curr[3]} [{ticks_to_days(curr[0])}, {ticks_to_days(curr[1])}) overlaps "
                    f"{nxt[2]}/{nxt[3]} [{ticks_to_days(nxt[0])}, {ticks_to_days(nxt[1])})."
                )

    # Check no task overlaps an engineer leave window.
    for leave in leave_windows:
        leave_start_tick = (leave.start_day - 1) * TICKS_PER_DAY
        leave_end_tick = leave.end_day * TICKS_PER_DAY
        for start_tick, end_tick, order_id, task_name in intervals_by_engineer.get(
            leave.engineer_id, []
        ):
            if start_tick < leave_end_tick and end_tick > leave_start_tick:
                errors.append(
                    f"Leave conflict for {leave.engineer_id}: {order_id}/{task_name} "
                    f"[{ticks_to_days(start_tick)}, {ticks_to_days(end_tick)}) overlaps leave "
                    f"Days {leave.start_day}-{leave.end_day}."
                )

    # Check frozen tasks remain identical (order, task, engineer, start, end).
    if frozen_tasks:
        df_lookup = {
            (str(r["Order_ID"]), str(r["Task_Name"])): (
                str(r["Assigned_Engineer"]),
                coordinate_to_ticks(float(r["Start_Day"])),
                coordinate_to_ticks(float(r["End_Day"])),
            )
            for _, r in df.iterrows()
        }
        for frozen in frozen_tasks:
            key = (frozen.order_id, frozen.task_name)
            actual = df_lookup.get(key)
            expected = (frozen.assigned_engineer, frozen.start_tick, frozen.end_tick)
            if actual != expected:
                errors.append(
                    f"Frozen task modified for {frozen.order_id}/{frozen.task_name}: "
                    f"expected {expected}, got {actual}."
                )

    # Recompute priority-weighted order tardiness independently.
    total_weighted_tardiness = 0.0
    final_skill = CANONICAL_SKILLS[-1]
    for order in orders_dataset.orders:
        final_pair = (order.order_id, final_skill)
        if final_pair in seen_pairs:
            completion_day = ticks_to_days(seen_pairs[final_pair][1])
            tardiness = max(0.0, completion_day - order.due_day)
            total_weighted_tardiness += order.priority_weight * tardiness

    return ValidationReport(
        valid=not errors,
        errors=tuple(errors),
        row_count=len(df),
        recomputed_weighted_tardiness_days=total_weighted_tardiness,
    )
