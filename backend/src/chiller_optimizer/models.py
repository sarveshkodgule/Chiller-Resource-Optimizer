"""Typed domain models for Phase 0 input data validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Skill(StrEnum):
    """Canonical sequential engineering phases / required skills."""

    THERMAL_SIZING = "Thermal Sizing"
    CAD_MODELING = "3D CAD Modeling"
    SHEET_METAL_PIPING = "Sheet Metal & Piping"
    ELECTRICAL_PLC = "Electrical & PLC"
    DRAWINGS_2D = "2D Manufacturing Drawings"


CANONICAL_SKILLS: tuple[str, ...] = tuple(skill.value for skill in Skill)

CANONICAL_SKILL_SET: frozenset[str] = frozenset(CANONICAL_SKILLS)


class EligibilityReasonCode(StrEnum):
    """Structured reason codes returned by the eligibility resolver."""

    ELIGIBLE_PRIMARY = "ELIGIBLE_PRIMARY"
    ELIGIBLE_SECONDARY = "ELIGIBLE_SECONDARY"
    INELIGIBLE_NO_SKILL = "INELIGIBLE_NO_SKILL"
    INELIGIBLE_CAPACITY_EXCEEDED = "INELIGIBLE_CAPACITY_EXCEEDED"


class DataValidationError(ValueError):
    """Raised when input JSON data fails schema or domain validation."""


@dataclass(frozen=True)
class Order:
    """A customer chiller order with sequential engineering phase durations."""

    order_id: str
    chiller_type: str
    capacity_tr: int
    priority_weight: int
    due_day: int
    task_durations_days: dict[str, float]


@dataclass(frozen=True)
class OrdersDataset:
    """Validated collection of orders for a planning scenario."""

    scenario: str
    start_day: int
    orders: tuple[Order, ...]


@dataclass(frozen=True)
class Engineer:
    """An engineering resource with primary/secondary skills and capacity limits."""

    engineer_id: str
    name: str
    primary_skills: tuple[str, ...]
    secondary_skills: tuple[str, ...]
    max_capacity_tr_by_skill: dict[str, int] = field(default_factory=dict)
    notes: str = ""


@dataclass(frozen=True)
class EngineersDataset:
    """Validated collection of engineers and secondary-skill multiplier."""

    secondary_skill_multiplier: float
    engineers: tuple[Engineer, ...]


@dataclass(frozen=True)
class LeaveWindow:
    """Inclusive working-day leave window for an engineer (e.g. Days 3 to 5)."""

    engineer_id: str
    start_day: int
    end_day: int
    reason: str = ""


@dataclass(frozen=True)
class DisruptionDataset:
    """Validated Scenario 2 disruption events (leave windows and added orders)."""

    scenario: str
    replan_start_day: int
    freeze_completed_through_day: int
    leave_windows: tuple[LeaveWindow, ...]
    added_orders: tuple[Order, ...]


@dataclass(frozen=True)
class EligibilityDecision:
    """Eligibility evaluation for one engineer on one order task."""

    engineer_id: str
    engineer_name: str
    order_id: str
    skill: str
    eligible: bool
    is_secondary_skill: bool
    duration_days: float | None
    duration_ticks: int | None
    reason_code: EligibilityReasonCode
    reason: str
