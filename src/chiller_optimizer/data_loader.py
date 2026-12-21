"""JSON loading and strict boundary validation for orders and engineers."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    CANONICAL_SKILL_SET,
    DataValidationError,
    Engineer,
    EngineersDataset,
    Order,
    OrdersDataset,
)


def _read_json_object(path: Path) -> dict[str, Any]:
    """Read a UTF-8 JSON file and ensure its root value is an object."""
    if not path.exists():
        raise DataValidationError(f"Input file not found: {path}")
    if not path.is_file():
        raise DataValidationError(f"Input path is not a file: {path}")

    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DataValidationError(f"Failed to read input file '{path}': {exc}") from exc

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise DataValidationError(
            f"Invalid JSON in '{path}' at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc

    if not isinstance(data, dict):
        raise DataValidationError(
            f"Expected top-level JSON object in '{path}', got {type(data).__name__}."
        )
    return data


def _require_key(obj: dict[str, Any], key: str, context: str) -> Any:
    if key not in obj:
        raise DataValidationError(f"{context}: missing required field '{key}'.")
    return obj[key]


def _require_non_empty_str(obj: dict[str, Any], key: str, context: str) -> str:
    value = _require_key(obj, key, context)
    if not isinstance(value, str) or not value.strip():
        raise DataValidationError(
            f"{context}: field '{key}' must be a non-empty string, got {value!r}."
        )
    return value.strip()


def _require_positive_int(obj: dict[str, Any], key: str, context: str) -> int:
    value = _require_key(obj, key, context)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise DataValidationError(
            f"{context}: field '{key}' must be a positive integer, got {value!r}."
        )
    return value


def _require_positive_number(value: Any, field_name: str, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DataValidationError(
            f"{context}: field '{field_name}' must be a positive number, got {value!r}."
        )
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise DataValidationError(
            f"{context}: field '{field_name}' must be > 0 and finite, got {value!r}."
        )
    return number


def _validate_skill_name(skill: Any, context: str) -> str:
    if not isinstance(skill, str) or not skill.strip():
        raise DataValidationError(f"{context}: skill name must be a non-empty string, got {skill!r}.")
    cleaned = skill.strip()
    if cleaned not in CANONICAL_SKILL_SET:
        valid_list = ", ".join(CANONICAL_SKILLS)
        raise DataValidationError(
            f"{context}: unknown skill '{cleaned}'. Valid skills are: {valid_list}."
        )
    return cleaned


def load_orders(path: Path) -> OrdersDataset:
    """Load and validate an orders JSON file."""
    raw = _read_json_object(path)
    context_root = f"{path.name}"

    scenario = _require_non_empty_str(raw, "scenario", context_root)
    start_day = _require_positive_int(raw, "start_day", context_root)

    raw_orders = _require_key(raw, "orders", context_root)
    if not isinstance(raw_orders, list) or not raw_orders:
        raise DataValidationError(f"{context_root}: field 'orders' must be a non-empty list.")

    seen_ids: set[str] = set()
    orders: list[Order] = []

    for index, entry in enumerate(raw_orders):
        ctx = f"{context_root} orders[{index}]"
        if not isinstance(entry, dict):
            raise DataValidationError(f"{ctx}: expected JSON object, got {type(entry).__name__}.")

        order_id = _require_non_empty_str(entry, "order_id", ctx)
        ctx = f"{context_root} order '{order_id}'"
        if order_id in seen_ids:
            raise DataValidationError(f"{ctx}: duplicate order_id '{order_id}'.")
        seen_ids.add(order_id)

        chiller_type = _require_non_empty_str(entry, "chiller_type", ctx)
        capacity_tr = _require_positive_int(entry, "capacity_tr", ctx)
        priority_weight = _require_positive_int(entry, "priority_weight", ctx)
        due_day = _require_positive_int(entry, "due_day", ctx)

        raw_durations = _require_key(entry, "task_durations_days", ctx)
        if not isinstance(raw_durations, dict) or not raw_durations:
            raise DataValidationError(
                f"{ctx}: field 'task_durations_days' must be a non-empty object."
            )

        validated_durations: dict[str, float] = {}
        for raw_skill, raw_duration in raw_durations.items():
            skill = _validate_skill_name(raw_skill, f"{ctx} task_durations_days")
            duration = _require_positive_number(
                raw_duration,
                f"task_durations_days['{skill}']",
                ctx,
            )
            if (duration * 2) % 1 != 0:
                raise DataValidationError(
                    f"{ctx}: duration for '{skill}' must be in 0.5-day increments, "
                    f"got {raw_duration!r}."
                )
            validated_durations[skill] = duration

        missing_skills = [skill for skill in CANONICAL_SKILLS if skill not in validated_durations]
        if missing_skills:
            raise DataValidationError(
                f"{ctx}: missing required task durations for: {', '.join(missing_skills)}."
            )

        ordered_durations = {skill: validated_durations[skill] for skill in CANONICAL_SKILLS}
        orders.append(
            Order(
                order_id=order_id,
                chiller_type=chiller_type,
                capacity_tr=capacity_tr,
                priority_weight=priority_weight,
                due_day=due_day,
                task_durations_days=ordered_durations,
            )
        )

    return OrdersDataset(
        scenario=scenario,
        start_day=start_day,
        orders=tuple(orders),
    )


def _load_skill_list(entry: dict[str, Any], key: str, ctx: str) -> tuple[str, ...]:
    raw_list = _require_key(entry, key, ctx)
    if not isinstance(raw_list, list):
        raise DataValidationError(f"{ctx}: field '{key}' must be a list.")

    skills: list[str] = []
    seen: set[str] = set()
    for raw_skill in raw_list:
        skill = _validate_skill_name(raw_skill, f"{ctx} {key}")
        if skill in seen:
            raise DataValidationError(f"{ctx}: duplicate skill '{skill}' in '{key}'.")
        seen.add(skill)
        skills.append(skill)
    return tuple(skills)


def load_engineers(path: Path) -> EngineersDataset:
    """Load and validate an engineers JSON file."""
    raw = _read_json_object(path)
    context_root = f"{path.name}"

    multiplier_raw = _require_key(raw, "secondary_skill_multiplier", context_root)
    multiplier = _require_positive_number(
        multiplier_raw,
        "secondary_skill_multiplier",
        context_root,
    )
    if multiplier < 1.0:
        raise DataValidationError(
            f"{context_root}: field 'secondary_skill_multiplier' must be >= 1.0, "
            f"got {multiplier_raw!r}."
        )

    raw_engineers = _require_key(raw, "engineers", context_root)
    if not isinstance(raw_engineers, list) or not raw_engineers:
        raise DataValidationError(f"{context_root}: field 'engineers' must be a non-empty list.")

    seen_ids: set[str] = set()
    engineers: list[Engineer] = []

    for index, entry in enumerate(raw_engineers):
        ctx = f"{context_root} engineers[{index}]"
        if not isinstance(entry, dict):
            raise DataValidationError(f"{ctx}: expected JSON object, got {type(entry).__name__}.")

        engineer_id = _require_non_empty_str(entry, "engineer_id", ctx)
        ctx = f"{context_root} engineer '{engineer_id}'"
        if engineer_id in seen_ids:
            raise DataValidationError(f"{ctx}: duplicate engineer_id '{engineer_id}'.")
        seen_ids.add(engineer_id)

        name = _require_non_empty_str(entry, "name", ctx)
        primary_skills = _load_skill_list(entry, "primary_skills", ctx)
        secondary_skills = _load_skill_list(entry, "secondary_skills", ctx)

        if not primary_skills and not secondary_skills:
            raise DataValidationError(
                f"{ctx}: engineer must have at least one primary or secondary skill."
            )

        overlap = sorted(set(primary_skills) & set(secondary_skills))
        if overlap:
            raise DataValidationError(
                f"{ctx}: skills cannot be both primary and secondary: {', '.join(overlap)}."
            )

        raw_caps = entry.get("max_capacity_tr_by_skill", {})
        if not isinstance(raw_caps, dict):
            raise DataValidationError(
                f"{ctx}: field 'max_capacity_tr_by_skill' must be an object."
            )

        assigned_skills = set(primary_skills) | set(secondary_skills)
        validated_caps: dict[str, int] = {}
        for raw_skill, raw_cap in raw_caps.items():
            skill = _validate_skill_name(raw_skill, f"{ctx} max_capacity_tr_by_skill")
            if skill not in assigned_skills:
                raise DataValidationError(
                    f"{ctx}: capacity limit provided for unassigned skill '{skill}'."
                )
            if isinstance(raw_cap, bool) or not isinstance(raw_cap, int) or raw_cap <= 0:
                raise DataValidationError(
                    f"{ctx}: max_capacity_tr_by_skill['{skill}'] must be a positive integer, "
                    f"got {raw_cap!r}."
                )
            validated_caps[skill] = raw_cap

        raw_notes = entry.get("notes", "")
        if not isinstance(raw_notes, str):
            raise DataValidationError(f"{ctx}: field 'notes' must be a string.")

        engineers.append(
            Engineer(
                engineer_id=engineer_id,
                name=name,
                primary_skills=primary_skills,
                secondary_skills=secondary_skills,
                max_capacity_tr_by_skill=validated_caps,
                notes=raw_notes,
            )
        )

    return EngineersDataset(
        secondary_skill_multiplier=multiplier,
        engineers=tuple(engineers),
    )
