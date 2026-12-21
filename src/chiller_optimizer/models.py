"""Typed domain models for Phase 0 input data validation."""

from __future__ import annotations

from dataclasses import dataclass, field

CANONICAL_SKILLS: tuple[str, ...] = (
    "Thermal Sizing",
    "3D CAD Modeling",
    "Sheet Metal & Piping",
    "Electrical & PLC",
    "2D Manufacturing Drawings",
)

CANONICAL_SKILL_SET: frozenset[str] = frozenset(CANONICAL_SKILLS)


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
