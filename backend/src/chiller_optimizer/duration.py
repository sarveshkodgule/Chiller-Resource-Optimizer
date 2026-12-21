"""Primary/secondary task duration calculation and half-day tick conversion."""

from __future__ import annotations

import math
from decimal import ROUND_CEILING, Decimal

from chiller_optimizer.models import TICKS_PER_DAY


def coordinate_to_ticks(day: float) -> int:
    """Convert a non-negative working-day coordinate (0.5-day increments) to ticks."""
    if isinstance(day, bool) or not isinstance(day, (int, float)):
        raise ValueError(f"Day coordinate must be a number, got {day!r}.")
    if not math.isfinite(day) or day < 0:
        raise ValueError(f"Day coordinate must be finite and >= 0, got {day!r}.")

    ticks_dec = Decimal(str(day)) * TICKS_PER_DAY
    if ticks_dec != int(ticks_dec):
        raise ValueError(
            f"Day coordinate must be in 0.5-day increments, got {day!r}."
        )
    return int(ticks_dec)


def days_to_ticks(days: float) -> int:
    """Convert positive working-day duration (in 0.5-day increments) to integer ticks."""
    if isinstance(days, bool) or not isinstance(days, (int, float)):
        raise ValueError(f"Duration days must be a number, got {days!r}.")
    if not math.isfinite(days) or days <= 0:
        raise ValueError(f"Duration days must be finite and > 0, got {days!r}.")
    return coordinate_to_ticks(days)


def ticks_to_days(ticks: int) -> float:
    """Convert integer half-day ticks to working days."""
    if isinstance(ticks, bool) or not isinstance(ticks, int) or ticks < 0:
        raise ValueError(f"Ticks must be a non-negative integer, got {ticks!r}.")
    return ticks / TICKS_PER_DAY


def calculate_task_duration_ticks(
    primary_duration_days: float,
    *,
    is_secondary_skill: bool,
    secondary_multiplier: float = 1.25,
) -> int:
    """Calculate task duration in half-day ticks.

    For secondary skills, applies:
        ``ceil(2 * primary_duration_days * secondary_multiplier)`` ticks
    using exact ``Decimal`` arithmetic to avoid floating-point rounding drift.
    """
    base_ticks = days_to_ticks(primary_duration_days)
    if not is_secondary_skill:
        return base_ticks

    if (
        isinstance(secondary_multiplier, bool)
        or not isinstance(secondary_multiplier, (int, float))
        or not math.isfinite(secondary_multiplier)
        or secondary_multiplier < 1.0
    ):
        raise ValueError(
            f"secondary_multiplier must be finite and >= 1.0, got {secondary_multiplier!r}."
        )

    scaled_ticks = Decimal(base_ticks) * Decimal(str(secondary_multiplier))
    return int(scaled_ticks.to_integral_value(rounding=ROUND_CEILING))


def calculate_task_duration_days(
    primary_duration_days: float,
    *,
    is_secondary_skill: bool,
    secondary_multiplier: float = 1.25,
) -> float:
    """Calculate task duration in working days (rounded up to nearest 0.5 day)."""
    ticks = calculate_task_duration_ticks(
        primary_duration_days,
        is_secondary_skill=is_secondary_skill,
        secondary_multiplier=secondary_multiplier,
    )
    return ticks_to_days(ticks)
