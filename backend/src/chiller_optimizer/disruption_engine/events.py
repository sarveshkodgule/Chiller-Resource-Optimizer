"""Typed models for generalized disruption events and audit history."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from chiller_optimizer.models import DataValidationError


class EventType(StrEnum):
    """All 28 atomic disruption event types.

    Combined scenarios (29-35) are represented as multiple atomic events inside
    one ``DisruptionEventBatch`` rather than hardcoded combo event types.
    """

    # Resource events (1-6)
    ENGINEER_LEAVE = "ENGINEER_LEAVE"
    MULTIPLE_ENGINEER_LEAVE = "MULTIPLE_ENGINEER_LEAVE"
    ENGINEER_UNAVAILABLE = "ENGINEER_UNAVAILABLE"
    ENGINEER_SKILL_UPDATED = "ENGINEER_SKILL_UPDATED"
    TEMPORARY_ENGINEER_ADDED = "TEMPORARY_ENGINEER_ADDED"
    ENGINEER_RETURNED = "ENGINEER_RETURNED"

    # Customer and order events (7-11)
    NEW_ORDER = "NEW_ORDER"
    ORDER_PRIORITY_CHANGED = "ORDER_PRIORITY_CHANGED"
    ORDER_DUE_DATE_CHANGED = "ORDER_DUE_DATE_CHANGED"
    ORDER_SPECIFICATION_CHANGED = "ORDER_SPECIFICATION_CHANGED"
    ORDER_CANCELLED = "ORDER_CANCELLED"

    # Task events (12-17)
    TASK_DURATION_INCREASED = "TASK_DURATION_INCREASED"
    TASK_DURATION_DECREASED = "TASK_DURATION_DECREASED"
    TASK_BLOCKED = "TASK_BLOCKED"
    TASK_UNBLOCKED = "TASK_UNBLOCKED"
    TASK_COMPLETED_EARLY = "TASK_COMPLETED_EARLY"
    REWORK_TASK_ADDED = "REWORK_TASK_ADDED"

    # Operational events (18-24)
    WORKING_DAY_CANCELLED = "WORKING_DAY_CANCELLED"
    WORKING_DAY_ADDED = "WORKING_DAY_ADDED"
    WORKSTATION_UNAVAILABLE = "WORKSTATION_UNAVAILABLE"
    EQUIPMENT_UNAVAILABLE = "EQUIPMENT_UNAVAILABLE"
    SOFTWARE_UNAVAILABLE = "SOFTWARE_UNAVAILABLE"
    SUPPLIER_INFORMATION_DELAYED = "SUPPLIER_INFORMATION_DELAYED"
    SYSTEM_OUTAGE = "SYSTEM_OUTAGE"

    # Management events (23-28)
    OVERTIME_APPROVED = "OVERTIME_APPROVED"
    OVERTIME_REJECTED = "OVERTIME_REJECTED"
    SUBCONTRACTOR_ADDED = "SUBCONTRACTOR_ADDED"
    SUBCONTRACTOR_REMOVED = "SUBCONTRACTOR_REMOVED"
    CROSS_TRAINING_COMPLETED = "CROSS_TRAINING_COMPLETED"
    MANAGEMENT_PRIORITY_OVERRIDE = "MANAGEMENT_PRIORITY_OVERRIDE"


ALL_EVENT_TYPES: frozenset[EventType] = frozenset(EventType)


class EventValidationError(DataValidationError):
    """Raised when a disruption event batch is invalid or contains unsupported events."""


@dataclass(frozen=True)
class DisruptionEvent:
    """One validated atomic disruption event."""

    event_id: str
    event_type: EventType
    payload: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    effective_day: int | None = None


@dataclass(frozen=True)
class DisruptionEventBatch:
    """An ordered batch of atomic disruption events applied at ``cutoff_day``."""

    scenario_id: str
    cutoff_day: int
    events: tuple[DisruptionEvent, ...]
    description: str = ""


@dataclass(frozen=True)
class EventAuditEntry:
    """Immutable audit log entry for one processed or rejected event."""

    sequence: int
    scenario_id: str
    cutoff_day: int
    event_id: str
    event_type: str
    status: str  # "VALIDATED", "APPLIED", "REJECTED"
    message: str
    payload: dict[str, Any] = field(default_factory=dict)
