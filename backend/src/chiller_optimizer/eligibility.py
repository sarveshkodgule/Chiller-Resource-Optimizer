"""Authoritative skill and capacity eligibility resolver for scheduling."""

from __future__ import annotations

from chiller_optimizer.duration import calculate_task_duration_ticks, ticks_to_days
from chiller_optimizer.models import (
    CANONICAL_SKILL_SET,
    EligibilityDecision,
    EligibilityReasonCode,
    Engineer,
    EngineersDataset,
    Order,
    Skill,
)


def _normalize_skill(skill: Skill | str) -> str:
    value = skill.value if isinstance(skill, Skill) else skill
    if value not in CANONICAL_SKILL_SET:
        raise ValueError(f"Unknown skill '{value}'.")
    return value


def evaluate_eligibility(
    order: Order,
    skill: Skill | str,
    engineer: Engineer,
    *,
    secondary_multiplier: float = 1.25,
) -> EligibilityDecision:
    """Evaluate whether an engineer can perform ``skill`` for ``order``.

    Returns an ``EligibilityDecision`` containing the eligibility flag, skill
    tier, computed duration (days and half-day ticks) if eligible, and a
    structured reason code for diagnostics and downstream scheduler construction.
    """
    skill_name = _normalize_skill(skill)
    if skill_name not in order.task_durations_days:
        raise ValueError(
            f"Order '{order.order_id}' has no duration defined for skill '{skill_name}'."
        )

    is_primary = skill_name in engineer.primary_skills
    is_secondary = skill_name in engineer.secondary_skills

    if not is_primary and not is_secondary:
        return EligibilityDecision(
            engineer_id=engineer.engineer_id,
            engineer_name=engineer.name,
            order_id=order.order_id,
            skill=skill_name,
            eligible=False,
            is_secondary_skill=False,
            duration_days=None,
            duration_ticks=None,
            reason_code=EligibilityReasonCode.INELIGIBLE_NO_SKILL,
            reason=f"{engineer.name} ({engineer.engineer_id}) does not hold '{skill_name}'.",
        )

    max_capacity = engineer.max_capacity_tr_by_skill.get(skill_name)
    if max_capacity is not None and order.capacity_tr > max_capacity:
        return EligibilityDecision(
            engineer_id=engineer.engineer_id,
            engineer_name=engineer.name,
            order_id=order.order_id,
            skill=skill_name,
            eligible=False,
            is_secondary_skill=is_secondary,
            duration_days=None,
            duration_ticks=None,
            reason_code=EligibilityReasonCode.INELIGIBLE_CAPACITY_EXCEEDED,
            reason=(
                f"{engineer.name} ({engineer.engineer_id}) is restricted to "
                f"<={max_capacity} TR for '{skill_name}' (order is {order.capacity_tr} TR)."
            ),
        )

    duration_ticks = calculate_task_duration_ticks(
        order.task_durations_days[skill_name],
        is_secondary_skill=is_secondary,
        secondary_multiplier=secondary_multiplier,
    )
    duration_days = ticks_to_days(duration_ticks)

    if is_secondary:
        return EligibilityDecision(
            engineer_id=engineer.engineer_id,
            engineer_name=engineer.name,
            order_id=order.order_id,
            skill=skill_name,
            eligible=True,
            is_secondary_skill=True,
            duration_days=duration_days,
            duration_ticks=duration_ticks,
            reason_code=EligibilityReasonCode.ELIGIBLE_SECONDARY,
            reason=(
                f"{engineer.name} ({engineer.engineer_id}) qualified via secondary skill "
                f"({secondary_multiplier}x -> {duration_days:g} days)."
            ),
        )

    return EligibilityDecision(
        engineer_id=engineer.engineer_id,
        engineer_name=engineer.name,
        order_id=order.order_id,
        skill=skill_name,
        eligible=True,
        is_secondary_skill=False,
        duration_days=duration_days,
        duration_ticks=duration_ticks,
        reason_code=EligibilityReasonCode.ELIGIBLE_PRIMARY,
        reason=(
            f"{engineer.name} ({engineer.engineer_id}) qualified via primary skill "
            f"({duration_days:g} days)."
        ),
    )


def get_eligibility_matrix(
    order: Order,
    skill: Skill | str,
    engineers_dataset: EngineersDataset,
) -> tuple[EligibilityDecision, ...]:
    """Return eligibility decisions for every engineer for ``(order, skill)``."""
    return tuple(
        evaluate_eligibility(
            order,
            skill,
            engineer,
            secondary_multiplier=engineers_dataset.secondary_skill_multiplier,
        )
        for engineer in engineers_dataset.engineers
    )


def get_eligible_engineers(
    order: Order,
    skill: Skill | str,
    engineers_dataset: EngineersDataset,
) -> tuple[EligibilityDecision, ...]:
    """Return only eligible engineer decisions for ``(order, skill)``."""
    return tuple(
        decision
        for decision in get_eligibility_matrix(order, skill, engineers_dataset)
        if decision.eligible
    )
