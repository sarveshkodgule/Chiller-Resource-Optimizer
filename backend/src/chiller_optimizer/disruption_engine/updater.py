"""Immutable PlanningDataUpdater for generalized disruption events."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

from chiller_optimizer.disruption_engine.events import (
    DisruptionEvent,
    DisruptionEventBatch,
    EventType,
    EventValidationError,
)
from chiller_optimizer.disruption_engine.manager import EventManager
from chiller_optimizer.duration import coordinate_to_ticks, days_to_ticks
from chiller_optimizer.models import (
    TICKS_PER_DAY,
    Engineer,
    EngineersDataset,
    LeaveWindow,
    Order,
    OrdersDataset,
)

D2_SUPPORTED_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.ENGINEER_LEAVE,
        EventType.MULTIPLE_ENGINEER_LEAVE,
        EventType.NEW_ORDER,
    }
)

D3_SUPPORTED_EVENT_TYPES: frozenset[EventType] = D2_SUPPORTED_EVENT_TYPES | frozenset(
    {
        EventType.ORDER_PRIORITY_CHANGED,
        EventType.MANAGEMENT_PRIORITY_OVERRIDE,
        EventType.ORDER_DUE_DATE_CHANGED,
        EventType.ORDER_SPECIFICATION_CHANGED,
        EventType.TASK_DURATION_INCREASED,
        EventType.TASK_DURATION_DECREASED,
    }
)

D4_SUPPORTED_EVENT_TYPES: frozenset[EventType] = D3_SUPPORTED_EVENT_TYPES | frozenset(
    {
        EventType.ENGINEER_UNAVAILABLE,
        EventType.ENGINEER_RETURNED,
        EventType.ORDER_CANCELLED,
        EventType.TASK_BLOCKED,
        EventType.TASK_UNBLOCKED,
        EventType.TASK_COMPLETED_EARLY,
        EventType.REWORK_TASK_ADDED,
    }
)

D5_SUPPORTED_EVENT_TYPES: frozenset[EventType] = D4_SUPPORTED_EVENT_TYPES | frozenset(
    {
        EventType.WORKING_DAY_CANCELLED,
        EventType.WORKING_DAY_ADDED,
        EventType.WORKSTATION_UNAVAILABLE,
        EventType.EQUIPMENT_UNAVAILABLE,
        EventType.SOFTWARE_UNAVAILABLE,
        EventType.SUPPLIER_INFORMATION_DELAYED,
        EventType.SYSTEM_OUTAGE,
    }
)

D6_SUPPORTED_EVENT_TYPES: frozenset[EventType] = D5_SUPPORTED_EVENT_TYPES | frozenset(
    {
        EventType.ENGINEER_SKILL_UPDATED,
        EventType.CROSS_TRAINING_COMPLETED,
        EventType.TEMPORARY_ENGINEER_ADDED,
        EventType.SUBCONTRACTOR_ADDED,
        EventType.SUBCONTRACTOR_REMOVED,
        EventType.OVERTIME_APPROVED,
        EventType.OVERTIME_REJECTED,
    }
)

SUPPORTED_EVENT_TYPES: frozenset[EventType] = D6_SUPPORTED_EVENT_TYPES


@dataclass(frozen=True)
class OvertimeApproval:
    """Approved overtime record for an engineer over a day window."""

    engineer_id: str
    start_day: int
    end_day: int
    extra_capacity_days: float


@dataclass(frozen=True)
class PlanningState:
    """Immutable snapshot of updated planning data after applying an event batch."""

    scenario_id: str
    cutoff_day: int
    freeze_completed_through_day: int
    orders_dataset: OrdersDataset
    engineers_dataset: EngineersDataset
    leave_windows: tuple[LeaveWindow, ...]
    applied_events: tuple[DisruptionEvent, ...]
    cancelled_order_ids: frozenset[str] = frozenset()
    task_earliest_start_ticks: dict[tuple[str, str], int] | None = None
    rework_duration_ticks: dict[tuple[str, str], int] | None = None
    early_completed_end_ticks: dict[tuple[str, str], int] | None = None
    skill_blackout_windows: tuple[tuple[str, int, int], ...] = ()
    skill_effective_start_ticks: dict[tuple[str, str], int] | None = None
    engineer_earliest_start_ticks: dict[str, int] | None = None
    engineer_latest_end_ticks: dict[str, int] | None = None
    approved_overtime: tuple[OvertimeApproval, ...] = ()
    resource_costs_per_day: dict[str, float] | None = None
    resume_interrupted: bool = False
    # What this batch itself changed, without events carried over from an earlier replan
    # (those are already part of the plan being repaired).
    new_rework_ticks: dict[tuple[str, str], int] | None = None
    changed_duration_keys: frozenset[tuple[str, str]] = frozenset()
    new_early_keys: frozenset[tuple[str, str]] = frozenset()


def _find_order_index(orders: list[Order], order_id: str, event_id: str) -> int:
    for idx, order in enumerate(orders):
        if order.order_id == order_id:
            return idx
    raise EventValidationError(f"Event '{event_id}': unknown order_id '{order_id}'.")


class PlanningDataUpdater:
    """Applies validated disruption events to produce a new ``PlanningState``.

    Input datasets are never mutated. Unsupported event types fail closed with
    ``EventValidationError``.
    """

    def __init__(
        self,
        *,
        supported_event_types: frozenset[EventType] = SUPPORTED_EVENT_TYPES,
    ) -> None:
        self._supported = supported_event_types

    def apply_batch(
        self,
        orders_dataset: OrdersDataset,
        engineers_dataset: EngineersDataset,
        batch: DisruptionEventBatch,
        *,
        event_manager: EventManager | None = None,
        carried_event_count: int = 0,
    ) -> PlanningState:
        """Apply all events in ``batch`` sequentially onto a cloned planning state.

        The first ``carried_event_count`` events come from an earlier, approved replan.
        """
        orders: list[Order] = list(orders_dataset.orders)
        engineers: list[Engineer] = list(engineers_dataset.engineers)
        existing_order_ids = {order.order_id for order in orders}
        valid_engineer_ids = {eng.engineer_id for eng in engineers}
        leave_windows: list[LeaveWindow] = []
        cancelled_orders: set[str] = set()
        task_release_ticks: dict[tuple[str, str], int] = {}
        rework_ticks: dict[tuple[str, str], int] = {}
        new_rework_ticks: dict[tuple[str, str], int] = {}
        changed_durations: set[tuple[str, str]] = set()
        new_early_keys: set[tuple[str, str]] = set()
        early_end_ticks: dict[tuple[str, str], int] = {}
        skill_blackouts: list[tuple[str, int, int]] = []
        skill_effective_ticks: dict[tuple[str, str], int] = {}
        eng_earliest_ticks: dict[str, int] = {}
        eng_latest_ticks: dict[str, int] = {}
        overtime_approvals: list[OvertimeApproval] = []
        resource_costs: dict[str, float] = {}
        applied: list[DisruptionEvent] = []

        for event_index, event in enumerate(batch.events):
            is_new = event_index >= carried_event_count
            if event.event_type not in self._supported:
                msg = (
                    f"Event '{event.event_id}' ({event.event_type.value}) is not yet "
                    "supported by PlanningDataUpdater."
                )
                if event_manager is not None:
                    event_manager.record_rejection(
                        scenario_id=batch.scenario_id,
                        cutoff_day=batch.cutoff_day,
                        event_id=event.event_id,
                        event_type=event.event_type.value,
                        message=msg,
                        payload=event.payload,
                    )
                raise EventValidationError(msg)

            payload = event.payload
            etype = event.event_type

            if etype in (EventType.ENGINEER_LEAVE, EventType.ENGINEER_UNAVAILABLE):
                eng_id = str(payload["engineer_id"])
                if eng_id not in valid_engineer_ids:
                    raise EventValidationError(
                        f"Event '{event.event_id}': unknown engineer_id '{eng_id}'."
                    )
                leave_windows.append(
                    LeaveWindow(
                        engineer_id=eng_id,
                        start_day=int(payload["start_day"]),
                        end_day=int(payload["end_day"]),
                        reason=event.reason or ("Unavailable" if etype is EventType.ENGINEER_UNAVAILABLE else "Leave"),
                    )
                )
                applied_msg = (
                    f"Marked {eng_id} unavailable Days {payload['start_day']}-{payload['end_day']}."
                )

            elif etype is EventType.MULTIPLE_ENGINEER_LEAVE:
                eng_ids = [str(item) for item in payload["engineer_ids"]]
                for eng_id in eng_ids:
                    if eng_id not in valid_engineer_ids:
                        raise EventValidationError(
                            f"Event '{event.event_id}': unknown engineer_id '{eng_id}'."
                        )
                    leave_windows.append(
                        LeaveWindow(
                            engineer_id=eng_id,
                            start_day=int(payload["start_day"]),
                            end_day=int(payload["end_day"]),
                            reason=event.reason or "Leave",
                        )
                    )
                applied_msg = (
                    f"Added leave for {', '.join(eng_ids)} "
                    f"Days {payload['start_day']}-{payload['end_day']}."
                )

            elif etype is EventType.ENGINEER_RETURNED:
                eng_id = str(payload["engineer_id"])
                return_day = int(payload["return_day"])
                updated_leaves: list[LeaveWindow] = []
                for lw in leave_windows:
                    if lw.engineer_id != eng_id or lw.end_day < return_day:
                        updated_leaves.append(lw)
                    elif lw.start_day < return_day:
                        updated_leaves.append(replace(lw, end_day=return_day - 1))
                leave_windows = updated_leaves
                applied_msg = f"Restored {eng_id} availability from Day {return_day}."

            elif etype is EventType.NEW_ORDER:
                order_id = str(payload["order_id"])
                if order_id in existing_order_ids:
                    raise EventValidationError(
                        f"Event '{event.event_id}': duplicate order_id '{order_id}'."
                    )
                existing_order_ids.add(order_id)
                orders.append(
                    Order(
                        order_id=order_id,
                        chiller_type=str(payload["chiller_type"]),
                        capacity_tr=int(payload["capacity_tr"]),
                        priority_weight=int(payload["priority_weight"]),
                        due_day=int(payload["due_day"]),
                        task_durations_days=dict(payload["task_durations_days"]),
                    )
                )
                applied_msg = (
                    f"Added order {order_id} (weight={payload['priority_weight']}, "
                    f"due Day {payload['due_day']})."
                )

            elif etype in (
                EventType.ORDER_PRIORITY_CHANGED,
                EventType.MANAGEMENT_PRIORITY_OVERRIDE,
            ):
                order_id = str(payload["order_id"])
                idx = _find_order_index(orders, order_id, event.event_id)
                old_order = orders[idx]
                new_weight = int(payload["priority_weight"])
                orders[idx] = replace(old_order, priority_weight=new_weight)
                applied_msg = (
                    f"Updated {order_id} priority_weight {old_order.priority_weight} -> {new_weight}."
                )

            elif etype is EventType.ORDER_DUE_DATE_CHANGED:
                order_id = str(payload["order_id"])
                idx = _find_order_index(orders, order_id, event.event_id)
                old_order = orders[idx]
                new_due = int(payload["due_day"])
                orders[idx] = replace(old_order, due_day=new_due)
                applied_msg = f"Updated {order_id} due_day {old_order.due_day} -> {new_due}."

            elif etype is EventType.ORDER_SPECIFICATION_CHANGED:
                order_id = str(payload["order_id"])
                idx = _find_order_index(orders, order_id, event.event_id)
                old_order = orders[idx]
                new_chiller_type = str(payload.get("chiller_type", old_order.chiller_type))
                new_capacity_tr = int(payload.get("capacity_tr", old_order.capacity_tr))
                new_durations = dict(old_order.task_durations_days)
                if "task_durations_days" in payload:
                    for skill_name, dur in payload["task_durations_days"].items():
                        if is_new and new_durations[skill_name] != float(dur):
                            changed_durations.add((order_id, skill_name))
                        new_durations[skill_name] = float(dur)
                orders[idx] = replace(
                    old_order,
                    chiller_type=new_chiller_type,
                    capacity_tr=new_capacity_tr,
                    task_durations_days=new_durations,
                )
                applied_msg = (
                    f"Updated {order_id} specs: type='{new_chiller_type}', "
                    f"capacity_tr={new_capacity_tr}."
                )

            elif etype is EventType.ORDER_CANCELLED:
                order_id = str(payload["order_id"])
                _find_order_index(orders, order_id, event.event_id)
                cancelled_orders.add(order_id)
                applied_msg = (
                    f"Cancelled order {order_id}; historical frozen tasks retained, "
                    "unfinished work removed from active planning."
                )

            elif etype in (EventType.TASK_DURATION_INCREASED, EventType.TASK_DURATION_DECREASED):
                order_id = str(payload["order_id"])
                task_name = str(payload["task_name"])
                delta_days = Decimal(str(payload["delta_days"]))
                idx = _find_order_index(orders, order_id, event.event_id)
                old_order = orders[idx]
                if task_name not in old_order.task_durations_days:
                    raise EventValidationError(
                        f"Event '{event.event_id}': order '{order_id}' has no task '{task_name}'."
                    )
                old_dur = Decimal(str(old_order.task_durations_days[task_name]))
                new_dur_dec = (
                    old_dur + delta_days
                    if etype is EventType.TASK_DURATION_INCREASED
                    else old_dur - delta_days
                )
                new_dur = float(new_dur_dec)
                if new_dur <= 0:
                    msg = (
                        f"Event '{event.event_id}': resulting duration for {order_id}/{task_name} "
                        f"must be > 0 (old={old_dur}, delta={delta_days})."
                    )
                    if event_manager is not None:
                        event_manager.record_rejection(
                            scenario_id=batch.scenario_id,
                            cutoff_day=batch.cutoff_day,
                            event_id=event.event_id,
                            event_type=etype.value,
                            message=msg,
                            payload=payload,
                        )
                    raise EventValidationError(msg)
                days_to_ticks(new_dur)
                new_durations = dict(old_order.task_durations_days)
                new_durations[task_name] = new_dur
                if is_new:
                    changed_durations.add((order_id, task_name))
                orders[idx] = replace(old_order, task_durations_days=new_durations)
                applied_msg = (
                    f"Updated {order_id}/{task_name} duration {float(old_dur):g}d -> {new_dur:g}d."
                )

            elif etype is EventType.TASK_BLOCKED:
                order_id = str(payload["order_id"])
                task_name = str(payload["task_name"])
                _find_order_index(orders, order_id, event.event_id)
                blocked_until_day = int(payload["blocked_until_day"])
                key = (order_id, task_name)
                release_tick = blocked_until_day * TICKS_PER_DAY
                task_release_ticks[key] = max(task_release_ticks.get(key, 0), release_tick)
                applied_msg = (
                    f"Blocked {order_id}/{task_name} until end of Day {blocked_until_day}."
                )

            elif etype is EventType.TASK_UNBLOCKED:
                order_id = str(payload["order_id"])
                task_name = str(payload["task_name"])
                _find_order_index(orders, order_id, event.event_id)
                task_release_ticks.pop((order_id, task_name), None)
                applied_msg = f"Unblocked {order_id}/{task_name}."

            elif etype is EventType.TASK_COMPLETED_EARLY:
                order_id = str(payload["order_id"])
                task_name = str(payload["task_name"])
                _find_order_index(orders, order_id, event.event_id)
                completed_day = float(payload["completed_day"])
                early_end_ticks[(order_id, task_name)] = coordinate_to_ticks(completed_day)
                if is_new:
                    new_early_keys.add((order_id, task_name))
                applied_msg = (
                    f"Recorded early completion of {order_id}/{task_name} at Day {completed_day:g}."
                )

            elif etype is EventType.REWORK_TASK_ADDED:
                order_id = str(payload["order_id"])
                task_name = str(payload["task_name"])
                _find_order_index(orders, order_id, event.event_id)
                add_ticks = days_to_ticks(float(payload["duration_days"]))
                key = (order_id, task_name)
                rework_ticks[key] = rework_ticks.get(key, 0) + add_ticks
                if is_new:
                    new_rework_ticks[key] = new_rework_ticks.get(key, 0) + add_ticks
                applied_msg = (
                    f"Added {float(payload['duration_days']):g}d rework to {order_id}/{task_name}."
                )

            elif etype is EventType.WORKING_DAY_CANCELLED:
                day = int(payload["day"])
                for eng in engineers_dataset.engineers:
                    leave_windows.append(
                        LeaveWindow(
                            engineer_id=eng.engineer_id,
                            start_day=day,
                            end_day=day,
                            reason=event.reason or "Working day cancelled",
                        )
                    )
                applied_msg = f"Cancelled working Day {day} for all engineers."

            elif etype is EventType.WORKING_DAY_ADDED:
                day = int(payload["day"])
                leave_windows = [
                    lw
                    for lw in leave_windows
                    if not (
                        lw.start_day == day
                        and lw.end_day == day
                        and "cancelled" in lw.reason.lower()
                    )
                ]
                applied_msg = f"Restored working Day {day}."

            elif etype in (
                EventType.WORKSTATION_UNAVAILABLE,
                EventType.EQUIPMENT_UNAVAILABLE,
                EventType.SOFTWARE_UNAVAILABLE,
            ):
                skill_name = str(payload["skill"])
                start_day = int(payload["start_day"])
                end_day = int(payload["end_day"])
                skill_blackouts.append(
                    (skill_name, (start_day - 1) * TICKS_PER_DAY, end_day * TICKS_PER_DAY)
                )
                applied_msg = (
                    f"Blocked skill '{skill_name}' Days {start_day}-{end_day} ({etype.value})."
                )

            elif etype is EventType.SUPPLIER_INFORMATION_DELAYED:
                order_id = str(payload["order_id"])
                task_name = str(payload["task_name"])
                _find_order_index(orders, order_id, event.event_id)
                avail_day = int(payload["available_day"])
                key = (order_id, task_name)
                release_tick = (avail_day - 1) * TICKS_PER_DAY
                task_release_ticks[key] = max(task_release_ticks.get(key, 0), release_tick)
                applied_msg = (
                    f"Delayed {order_id}/{task_name} until supplier info on Day {avail_day}."
                )

            elif etype is EventType.SYSTEM_OUTAGE:
                start_day = int(payload["start_day"])
                end_day = int(payload["end_day"])
                for eng in engineers:
                    leave_windows.append(
                        LeaveWindow(
                            engineer_id=eng.engineer_id,
                            start_day=start_day,
                            end_day=end_day,
                            reason=event.reason or "System outage",
                        )
                    )
                applied_msg = (
                    f"Recorded system outage Days {start_day}-{end_day} for all engineers."
                )

            elif etype in (EventType.ENGINEER_SKILL_UPDATED, EventType.CROSS_TRAINING_COMPLETED):
                eng_id = str(payload["engineer_id"])
                skill_name = str(payload["skill"])
                proficiency = str(payload["proficiency"]).upper()
                eff_day = int(event.effective_day or payload.get("effective_day", batch.cutoff_day))
                eng_idx = next(
                    (i for i, e in enumerate(engineers) if e.engineer_id == eng_id),
                    None,
                )
                if eng_idx is None:
                    raise EventValidationError(
                        f"Event '{event.event_id}': unknown engineer_id '{eng_id}'."
                    )
                old_eng = engineers[eng_idx]
                primary = [s for s in old_eng.primary_skills if s != skill_name]
                secondary = [s for s in old_eng.secondary_skills if s != skill_name]
                if proficiency == "PRIMARY":
                    primary.append(skill_name)
                else:
                    secondary.append(skill_name)
                caps = dict(old_eng.max_capacity_tr_by_skill)
                if "max_capacity_tr" in payload and payload["max_capacity_tr"] is not None:
                    caps[skill_name] = int(payload["max_capacity_tr"])
                engineers[eng_idx] = replace(
                    old_eng,
                    primary_skills=tuple(primary),
                    secondary_skills=tuple(secondary),
                    max_capacity_tr_by_skill=caps,
                )
                skill_effective_ticks[(eng_id, skill_name)] = (eff_day - 1) * TICKS_PER_DAY
                applied_msg = (
                    f"Updated {eng_id} skill '{skill_name}' to {proficiency} "
                    f"effective Day {eff_day}."
                )

            elif etype in (EventType.TEMPORARY_ENGINEER_ADDED, EventType.SUBCONTRACTOR_ADDED):
                eng_id = str(payload["engineer_id"])
                if eng_id in valid_engineer_ids:
                    raise EventValidationError(
                        f"Event '{event.event_id}': duplicate engineer_id '{eng_id}'."
                    )
                valid_engineer_ids.add(eng_id)
                caps = {
                    str(k): int(v)
                    for k, v in payload.get("max_capacity_tr_by_skill", {}).items()
                }
                new_eng = Engineer(
                    engineer_id=eng_id,
                    name=str(payload["name"]),
                    primary_skills=tuple(str(s) for s in payload["primary_skills"]),
                    secondary_skills=tuple(str(s) for s in payload["secondary_skills"]),
                    max_capacity_tr_by_skill=caps,
                    notes=event.reason or etype.value,
                )
                engineers.append(new_eng)
                if "start_day" in payload and payload["start_day"] is not None:
                    eng_earliest_ticks[eng_id] = (int(payload["start_day"]) - 1) * TICKS_PER_DAY
                if "end_day" in payload and payload["end_day"] is not None:
                    eng_latest_ticks[eng_id] = int(payload["end_day"]) * TICKS_PER_DAY
                if "cost_per_day" in payload and payload["cost_per_day"] is not None:
                    resource_costs[eng_id] = float(payload["cost_per_day"])
                applied_msg = f"Added resource {eng_id} ({new_eng.name}) via {etype.value}."

            elif etype is EventType.SUBCONTRACTOR_REMOVED:
                eng_id = str(payload["engineer_id"])
                if eng_id not in valid_engineer_ids:
                    raise EventValidationError(
                        f"Event '{event.event_id}': unknown engineer_id '{eng_id}'."
                    )
                eff_day = int(event.effective_day or payload.get("effective_day", batch.cutoff_day))
                eng_latest_ticks[eng_id] = (eff_day - 1) * TICKS_PER_DAY
                applied_msg = f"Removed subcontractor {eng_id} effective Day {eff_day}."

            elif etype is EventType.OVERTIME_APPROVED:
                eng_id = str(payload["engineer_id"])
                if eng_id not in valid_engineer_ids:
                    raise EventValidationError(
                        f"Event '{event.event_id}': unknown engineer_id '{eng_id}'."
                    )
                overtime_approvals.append(
                    OvertimeApproval(
                        engineer_id=eng_id,
                        start_day=int(payload["start_day"]),
                        end_day=int(payload["end_day"]),
                        extra_capacity_days=float(payload["extra_capacity_days"]),
                    )
                )
                applied_msg = (
                    f"Approved overtime for {eng_id} Days {payload['start_day']}-"
                    f"{payload['end_day']} (+{float(payload['extra_capacity_days']):g}d/day)."
                )

            elif etype is EventType.OVERTIME_REJECTED:
                eng_id = str(payload["engineer_id"])
                r_start = int(payload["start_day"])
                r_end = int(payload["end_day"])
                overtime_approvals = [
                    ot
                    for ot in overtime_approvals
                    if not (
                        ot.engineer_id == eng_id
                        and ot.start_day <= r_end
                        and ot.end_day >= r_start
                    )
                ]
                applied_msg = f"Rejected overtime for {eng_id} Days {r_start}-{r_end}."

            else:
                raise EventValidationError(f"Unhandled event_type '{etype.value}'.")

            applied.append(event)
            if event_manager is not None:
                event_manager.record_event(
                    scenario_id=batch.scenario_id,
                    cutoff_day=batch.cutoff_day,
                    event=event,
                    status="APPLIED",
                    message=applied_msg,
                )

        updated_orders_ds = OrdersDataset(
            scenario=batch.scenario_id,
            start_day=orders_dataset.start_day,
            orders=tuple(orders),
        )
        updated_engineers_ds = EngineersDataset(
            secondary_skill_multiplier=engineers_dataset.secondary_skill_multiplier,
            engineers=tuple(engineers),
        )
        return PlanningState(
            scenario_id=batch.scenario_id,
            cutoff_day=batch.cutoff_day,
            freeze_completed_through_day=max(0, batch.cutoff_day - 1),
            orders_dataset=updated_orders_ds,
            engineers_dataset=updated_engineers_ds,
            leave_windows=tuple(leave_windows),
            applied_events=tuple(applied),
            cancelled_order_ids=frozenset(cancelled_orders),
            task_earliest_start_ticks=task_release_ticks,
            rework_duration_ticks=rework_ticks,
            early_completed_end_ticks=early_end_ticks,
            skill_blackout_windows=tuple(skill_blackouts),
            skill_effective_start_ticks=skill_effective_ticks,
            engineer_earliest_start_ticks=eng_earliest_ticks,
            engineer_latest_end_ticks=eng_latest_ticks,
            approved_overtime=tuple(overtime_approvals),
            resource_costs_per_day=resource_costs,
            new_rework_ticks=new_rework_ticks,
            changed_duration_keys=frozenset(changed_durations),
            new_early_keys=frozenset(new_early_keys),
        )
