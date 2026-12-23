"""Typed domain models for Phase 0 input data validation."""

from __future__ import annotations

from collections.abc import Iterable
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

TICKS_PER_DAY: int = 2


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


def leave_tick_ranges(
    leave_windows: Iterable[LeaveWindow], engineer_id: str, *, from_tick: int = 0
) -> list[tuple[int, int]]:
    """One engineer's leave as merged ``[start, end)`` ticks, ignoring time before ``from_tick``."""
    ranges = sorted(
        (max(from_tick, (lw.start_day - 1) * TICKS_PER_DAY), lw.end_day * TICKS_PER_DAY)
        for lw in leave_windows
        if lw.engineer_id == engineer_id
    )
    merged: list[tuple[int, int]] = []
    for start, end in ranges:
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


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


class SolverStatus(StrEnum):
    """Explicit solver status reported by CP-SAT."""

    OPTIMAL = "OPTIMAL"
    FEASIBLE = "FEASIBLE"
    INFEASIBLE = "INFEASIBLE"
    MODEL_INVALID = "MODEL_INVALID"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class ScheduledTask:
    """A single scheduled task assignment using half-open intervals [start, end).

    Day coordinate convention:
    - Tick 0 = 0.0 elapsed working days (start of Day 1).
    - Tick 2 = 1.0 elapsed working days (end of Day 1 / start of Day 2).
    - Tick 2*d = d.0 elapsed working days (end of Day d).
    """

    order_id: str
    task_name: str
    assigned_engineer: str
    start_tick: int
    end_tick: int
    duration_ticks: int
    is_secondary_skill: bool

    @property
    def start_day(self) -> float:
        return self.start_tick / TICKS_PER_DAY

    @property
    def end_day(self) -> float:
        return self.end_tick / TICKS_PER_DAY

    @property
    def duration_days(self) -> float:
        return self.duration_ticks / TICKS_PER_DAY


@dataclass(frozen=True)
class OrderSummary:
    """Completion and tardiness summary for one order."""

    order_id: str
    chiller_type: str
    priority_weight: int
    due_day: int
    completion_day: float
    tardiness_days: float
    weighted_tardiness_days: float


@dataclass(frozen=True)
class ScheduleResult:
    """Complete result of a CP-SAT scheduling solve."""

    scenario: str
    status: SolverStatus
    horizon_days: int
    time_limit_seconds: float
    random_seed: int
    wall_time_seconds: float
    objective_weighted_tardiness_ticks: int | None
    objective_weighted_tardiness_days: float | None
    tasks: tuple[ScheduledTask, ...]
    order_summaries: tuple[OrderSummary, ...]
    message: str = ""

    @property
    def has_solution(self) -> bool:
        return self.status in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE)
