"""Strict JSON loader and fail-closed validator for disruption event batches."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from chiller_optimizer.disruption_engine.events import (
    ALL_EVENT_TYPES,
    DisruptionEvent,
    DisruptionEventBatch,
    EventType,
    EventValidationError,
)
from chiller_optimizer.duration import days_to_ticks
from chiller_optimizer.models import CANONICAL_SKILLS, CANONICAL_SKILL_SET


def _require_key(obj: dict[str, Any], key: str, ctx: str) -> Any:
    if key not in obj:
        raise EventValidationError(f"{ctx}: missing required field '{key}'.")
    return obj[key]


def _require_non_empty_str(obj: dict[str, Any], key: str, ctx: str) -> str:
    value = _require_key(obj, key, ctx)
    if not isinstance(value, str) or not value.strip():
        raise EventValidationError(
            f"{ctx}: field '{key}' must be a non-empty string, got {value!r}."
        )
    return value.strip()


def _require_positive_int(obj: dict[str, Any], key: str, ctx: str) -> int:
    value = _require_key(obj, key, ctx)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise EventValidationError(
            f"{ctx}: field '{key}' must be a positive integer, got {value!r}."
        )
    return value


def _require_positive_half_day(obj: dict[str, Any], key: str, ctx: str) -> float:
    value = _require_key(obj, key, ctx)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EventValidationError(
            f"{ctx}: field '{key}' must be a positive number, got {value!r}."
        )
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise EventValidationError(f"{ctx}: field '{key}' must be > 0 and finite, got {value!r}.")
    try:
        days_to_ticks(number)
    except ValueError as exc:
        raise EventValidationError(
            f"{ctx}: field '{key}' must be in 0.5-day increments, got {value!r}."
        ) from exc
    return number


def _require_skill(skill: Any, field_name: str, ctx: str) -> str:
    if not isinstance(skill, str) or skill.strip() not in CANONICAL_SKILL_SET:
        valid = ", ".join(CANONICAL_SKILLS)
        raise EventValidationError(
            f"{ctx}: unknown skill {skill!r} in '{field_name}'. Valid skills: {valid}."
        )
    return skill.strip()


def _require_skill_list(obj: dict[str, Any], key: str, ctx: str) -> list[str]:
    raw_list = _require_key(obj, key, ctx)
    if not isinstance(raw_list, list):
        raise EventValidationError(f"{ctx}: field '{key}' must be a list.")
    return [_require_skill(item, key, ctx) for item in raw_list]


def _validate_day_range(raw: dict[str, Any], ctx: str) -> tuple[int, int]:
    start_day = _require_positive_int(raw, "start_day", ctx)
    end_day = _require_positive_int(raw, "end_day", ctx)
    if end_day < start_day:
        raise EventValidationError(
            f"{ctx}: end_day ({end_day}) cannot be earlier than start_day ({start_day})."
        )
    return start_day, end_day


def _check_engineer_exists(
    engineer_id: str,
    valid_engineer_ids: set[str] | None,
    ctx: str,
) -> None:
    if valid_engineer_ids is not None and engineer_id not in valid_engineer_ids:
        raise EventValidationError(f"{ctx}: unknown engineer_id '{engineer_id}'.")


def _check_order_exists(
    order_id: str,
    existing_order_ids: set[str] | None,
    ctx: str,
) -> None:
    if existing_order_ids is not None and order_id not in existing_order_ids:
        raise EventValidationError(f"{ctx}: unknown order_id '{order_id}'.")


class EventValidator:
    """Validates atomic disruption events and rejects unknown or unsupported types."""

    def __init__(
        self,
        *,
        existing_order_ids: set[str] | None = None,
        valid_engineer_ids: set[str] | None = None,
        supported_event_types: frozenset[EventType] | None = None,
    ) -> None:
        self._base_order_ids = set(existing_order_ids) if existing_order_ids is not None else None
        self._base_engineer_ids = (
            set(valid_engineer_ids) if valid_engineer_ids is not None else None
        )
        self._supported = supported_event_types if supported_event_types is not None else ALL_EVENT_TYPES

    def validate_batch_dict(self, raw: dict[str, Any], source_name: str = "events") -> DisruptionEventBatch:
        """Validate a parsed JSON object into a typed ``DisruptionEventBatch``."""
        if not isinstance(raw, dict):
            raise EventValidationError(
                f"{source_name}: expected top-level JSON object, got {type(raw).__name__}."
            )

        scenario_id = _require_non_empty_str(raw, "scenario_id", source_name)
        cutoff_day = _require_positive_int(raw, "cutoff_day", source_name)
        description = raw.get("description", "")
        if not isinstance(description, str):
            raise EventValidationError(f"{source_name}: field 'description' must be a string.")

        raw_events = _require_key(raw, "events", source_name)
        if not isinstance(raw_events, list) or not raw_events:
            raise EventValidationError(f"{source_name}: field 'events' must be a non-empty list.")

        known_orders = set(self._base_order_ids) if self._base_order_ids is not None else None
        known_engineers = (
            set(self._base_engineer_ids) if self._base_engineer_ids is not None else None
        )
        seen_event_ids: set[str] = set()
        events: list[DisruptionEvent] = []

        for idx, entry in enumerate(raw_events):
            ctx = f"{source_name} events[{idx}]"
            if not isinstance(entry, dict):
                raise EventValidationError(
                    f"{ctx}: expected JSON object, got {type(entry).__name__}."
                )

            raw_type = _require_non_empty_str(entry, "event_type", ctx)
            try:
                event_type = EventType(raw_type)
            except ValueError as exc:
                raise EventValidationError(
                    f"{ctx}: unknown event_type '{raw_type}'."
                ) from exc

            if event_type not in self._supported:
                raise EventValidationError(
                    f"{ctx}: event_type '{event_type.value}' is not yet supported in this phase."
                )

            default_event_id = f"{scenario_id}-E{idx + 1:03d}"
            event_id = str(entry.get("event_id", default_event_id)).strip() or default_event_id
            if event_id in seen_event_ids:
                raise EventValidationError(f"{ctx}: duplicate event_id '{event_id}'.")
            seen_event_ids.add(event_id)

            reason = entry.get("reason", "")
            if not isinstance(reason, str):
                raise EventValidationError(f"{ctx}: field 'reason' must be a string.")

            effective_day: int | None = None
            if "effective_day" in entry and entry["effective_day"] is not None:
                effective_day = _require_positive_int(entry, "effective_day", ctx)

            payload = self._validate_event_payload(
                event_type,
                entry,
                ctx,
                known_orders,
                known_engineers,
            )
            events.append(
                DisruptionEvent(
                    event_id=event_id,
                    event_type=event_type,
                    payload=payload,
                    reason=reason,
                    effective_day=effective_day,
                )
            )

        return DisruptionEventBatch(
            scenario_id=scenario_id,
            cutoff_day=cutoff_day,
            events=tuple(events),
            description=description,
        )

    def _validate_event_payload(
        self,
        event_type: EventType,
        entry: dict[str, Any],
        ctx: str,
        known_orders: set[str] | None,
        known_engineers: set[str] | None,
    ) -> dict[str, Any]:
        payload = {
            k: v
            for k, v in entry.items()
            if k not in ("event_id", "event_type", "reason", "effective_day")
        }

        if event_type in (EventType.ENGINEER_LEAVE, EventType.ENGINEER_UNAVAILABLE):
            eng_id = _require_non_empty_str(entry, "engineer_id", ctx)
            _check_engineer_exists(eng_id, known_engineers, ctx)
            _validate_day_range(entry, ctx)
            return payload

        if event_type is EventType.MULTIPLE_ENGINEER_LEAVE:
            eng_ids = _require_key(entry, "engineer_ids", ctx)
            if not isinstance(eng_ids, list) or not eng_ids:
                raise EventValidationError(f"{ctx}: 'engineer_ids' must be a non-empty list.")
            for eng_id in eng_ids:
                if not isinstance(eng_id, str) or not eng_id.strip():
                    raise EventValidationError(f"{ctx}: invalid engineer ID {eng_id!r}.")
                _check_engineer_exists(eng_id.strip(), known_engineers, ctx)
            _validate_day_range(entry, ctx)
            return payload

        if event_type is EventType.ENGINEER_RETURNED:
            eng_id = _require_non_empty_str(entry, "engineer_id", ctx)
            _check_engineer_exists(eng_id, known_engineers, ctx)
            _require_positive_int(entry, "return_day", ctx)
            return payload

        if event_type in (EventType.ENGINEER_SKILL_UPDATED, EventType.CROSS_TRAINING_COMPLETED):
            eng_id = _require_non_empty_str(entry, "engineer_id", ctx)
            _check_engineer_exists(eng_id, known_engineers, ctx)
            _require_skill(entry.get("skill"), "skill", ctx)
            proficiency = _require_non_empty_str(entry, "proficiency", ctx).upper()
            if proficiency not in ("PRIMARY", "SECONDARY"):
                raise EventValidationError(
                    f"{ctx}: 'proficiency' must be 'PRIMARY' or 'SECONDARY', got {proficiency!r}."
                )
            _require_positive_int(entry, "effective_day", ctx)
            return payload

        if event_type in (EventType.TEMPORARY_ENGINEER_ADDED, EventType.SUBCONTRACTOR_ADDED):
            eng_id = _require_non_empty_str(entry, "engineer_id", ctx)
            if known_engineers is not None and eng_id in known_engineers:
                raise EventValidationError(f"{ctx}: duplicate engineer_id '{eng_id}'.")
            _require_non_empty_str(entry, "name", ctx)
            primary = _require_skill_list(entry, "primary_skills", ctx)
            secondary = _require_skill_list(entry, "secondary_skills", ctx)
            if not primary and not secondary:
                raise EventValidationError(
                    f"{ctx}: added resource '{eng_id}' must have at least one skill."
                )
            if "start_day" in entry or "end_day" in entry:
                _validate_day_range(entry, ctx)
            if known_engineers is not None:
                known_engineers.add(eng_id)
            return payload

        if event_type is EventType.SUBCONTRACTOR_REMOVED:
            eng_id = _require_non_empty_str(entry, "engineer_id", ctx)
            _check_engineer_exists(eng_id, known_engineers, ctx)
            _require_positive_int(entry, "effective_day", ctx)
            return payload

        if event_type is EventType.NEW_ORDER:
            order_id = _require_non_empty_str(entry, "order_id", ctx)
            if known_orders is not None and order_id in known_orders:
                raise EventValidationError(f"{ctx}: duplicate order_id '{order_id}'.")
            _require_non_empty_str(entry, "chiller_type", ctx)
            _require_positive_int(entry, "capacity_tr", ctx)
            _require_positive_int(entry, "priority_weight", ctx)
            _require_positive_int(entry, "due_day", ctx)
            dur_key = (
                "task_durations_days"
                if "task_durations_days" in entry
                else "task_durations"
            )
            raw_durs = _require_key(entry, dur_key, ctx)
            if not isinstance(raw_durs, dict) or not raw_durs:
                raise EventValidationError(f"{ctx}: '{dur_key}' must be a non-empty object.")
            validated_durs: dict[str, float] = {}
            for skill_raw, dur_val in raw_durs.items():
                skill_name = _require_skill(skill_raw, dur_key, ctx)
                validated_durs[skill_name] = _require_positive_half_day(
                    raw_durs, skill_raw, ctx
                )
            missing = [s for s in CANONICAL_SKILLS if s not in validated_durs]
            if missing:
                raise EventValidationError(
                    f"{ctx}: missing required task durations for: {', '.join(missing)}."
                )
            if known_orders is not None:
                known_orders.add(order_id)
            payload["task_durations_days"] = {s: validated_durs[s] for s in CANONICAL_SKILLS}
            payload.pop("task_durations", None)
            return payload

        if event_type in (EventType.ORDER_PRIORITY_CHANGED, EventType.MANAGEMENT_PRIORITY_OVERRIDE):
            order_id = _require_non_empty_str(entry, "order_id", ctx)
            _check_order_exists(order_id, known_orders, ctx)
            _require_positive_int(entry, "priority_weight", ctx)
            return payload

        if event_type is EventType.ORDER_DUE_DATE_CHANGED:
            order_id = _require_non_empty_str(entry, "order_id", ctx)
            _check_order_exists(order_id, known_orders, ctx)
            _require_positive_int(entry, "due_day", ctx)
            return payload

        if event_type is EventType.ORDER_SPECIFICATION_CHANGED:
            order_id = _require_non_empty_str(entry, "order_id", ctx)
            _check_order_exists(order_id, known_orders, ctx)
            if "capacity_tr" in entry:
                _require_positive_int(entry, "capacity_tr", ctx)
            if "chiller_type" in entry:
                _require_non_empty_str(entry, "chiller_type", ctx)
            dur_key = (
                "task_durations_days"
                if "task_durations_days" in entry
                else ("task_durations" if "task_durations" in entry else None)
            )
            if dur_key is not None:
                raw_durs = entry[dur_key]
                if not isinstance(raw_durs, dict) or not raw_durs:
                    raise EventValidationError(f"{ctx}: '{dur_key}' must be a non-empty object.")
                validated_overrides: dict[str, float] = {}
                for skill_raw in raw_durs:
                    skill_name = _require_skill(skill_raw, dur_key, ctx)
                    validated_overrides[skill_name] = _require_positive_half_day(
                        raw_durs, skill_raw, ctx
                    )
                payload["task_durations_days"] = validated_overrides
                payload.pop("task_durations", None)
            return payload

        if event_type is EventType.ORDER_CANCELLED:
            order_id = _require_non_empty_str(entry, "order_id", ctx)
            _check_order_exists(order_id, known_orders, ctx)
            return payload

        if event_type in (EventType.TASK_DURATION_INCREASED, EventType.TASK_DURATION_DECREASED):
            order_id = _require_non_empty_str(entry, "order_id", ctx)
            _check_order_exists(order_id, known_orders, ctx)
            _require_skill(entry.get("task_name"), "task_name", ctx)
            _require_positive_half_day(entry, "delta_days", ctx)
            return payload

        if event_type is EventType.TASK_BLOCKED:
            order_id = _require_non_empty_str(entry, "order_id", ctx)
            _check_order_exists(order_id, known_orders, ctx)
            _require_skill(entry.get("task_name"), "task_name", ctx)
            _require_positive_int(entry, "blocked_until_day", ctx)
            return payload

        if event_type in (EventType.TASK_UNBLOCKED, EventType.TASK_COMPLETED_EARLY):
            order_id = _require_non_empty_str(entry, "order_id", ctx)
            _check_order_exists(order_id, known_orders, ctx)
            _require_skill(entry.get("task_name"), "task_name", ctx)
            if event_type is EventType.TASK_COMPLETED_EARLY:
                _require_positive_half_day(entry, "completed_day", ctx)
            return payload

        if event_type is EventType.REWORK_TASK_ADDED:
            order_id = _require_non_empty_str(entry, "order_id", ctx)
            _check_order_exists(order_id, known_orders, ctx)
            _require_skill(entry.get("task_name"), "task_name", ctx)
            _require_positive_half_day(entry, "duration_days", ctx)
            return payload

        if event_type in (EventType.WORKING_DAY_CANCELLED, EventType.WORKING_DAY_ADDED):
            _require_positive_int(entry, "day", ctx)
            return payload

        if event_type in (
            EventType.WORKSTATION_UNAVAILABLE,
            EventType.EQUIPMENT_UNAVAILABLE,
            EventType.SOFTWARE_UNAVAILABLE,
        ):
            _require_skill(entry.get("skill"), "skill", ctx)
            _validate_day_range(entry, ctx)
            return payload

        if event_type is EventType.SYSTEM_OUTAGE:
            _validate_day_range(entry, ctx)
            return payload

        if event_type is EventType.SUPPLIER_INFORMATION_DELAYED:
            order_id = _require_non_empty_str(entry, "order_id", ctx)
            _check_order_exists(order_id, known_orders, ctx)
            _require_skill(entry.get("task_name"), "task_name", ctx)
            _require_positive_int(entry, "available_day", ctx)
            return payload

        if event_type is EventType.OVERTIME_APPROVED:
            eng_id = _require_non_empty_str(entry, "engineer_id", ctx)
            _check_engineer_exists(eng_id, known_engineers, ctx)
            _validate_day_range(entry, ctx)
            _require_positive_half_day(entry, "extra_capacity_days", ctx)
            return payload

        if event_type is EventType.OVERTIME_REJECTED:
            eng_id = _require_non_empty_str(entry, "engineer_id", ctx)
            _check_engineer_exists(eng_id, known_engineers, ctx)
            _validate_day_range(entry, ctx)
            return payload

        raise EventValidationError(f"{ctx}: unhandled event_type '{event_type.value}'.")


def load_event_batch(
    path: Path,
    *,
    existing_order_ids: set[str] | None = None,
    valid_engineer_ids: set[str] | None = None,
    supported_event_types: frozenset[EventType] | None = None,
) -> DisruptionEventBatch:
    """Load and validate a disruption event batch JSON file."""
    if not path.exists():
        raise EventValidationError(f"Event file not found: {path}")
    if not path.is_file():
        raise EventValidationError(f"Event path is not a file: {path}")

    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise EventValidationError(f"Failed to read event file '{path}': {exc}") from exc

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise EventValidationError(
            f"Invalid JSON in '{path}' at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc

    validator = EventValidator(
        existing_order_ids=existing_order_ids,
        valid_engineer_ids=valid_engineer_ids,
        supported_event_types=supported_event_types,
    )
    return validator.validate_batch_dict(data, source_name=path.name)
