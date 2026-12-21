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

SUPPORTED_EVENT_TYPES: frozenset[EventType] = D5_SUPPORTED_EVENT_TYPES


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
    ) -> PlanningState:
        """Apply all events in ``batch`` sequentially onto a cloned planning state."""
        orders: list[Order] = list(orders_dataset.orders)
        existing_order_ids = {order.order_id for order in orders}
        valid_engineer_ids = {eng.engineer_id for eng in engineers_dataset.engineers}
        leave_windows: list[LeaveWindow] = []
        cancelled_orders: set[str] = set()
        task_release_ticks: dict[tuple[str, str], int] = {}
        rework_ticks: dict[tuple[str, str], int] = {}
        early_end_ticks: dict[tuple[str, str], int] = {}
        skill_blackouts: list[tuple[str, int, int]] = []
        applied: list[DisruptionEvent] = []

        for event in batch.events:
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
                for eng in engineers_dataset.engineers:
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
        return PlanningState(
            scenario_id=batch.scenario_id,
            cutoff_day=batch.cutoff_day,
            freeze_completed_through_day=max(0, batch.cutoff_day - 1),
            orders_dataset=updated_orders_ds,
            engineers_dataset=engineers_dataset,
            leave_windows=tuple(leave_windows),
            applied_events=tuple(applied),
            cancelled_order_ids=frozenset(cancelled_orders),
            task_earliest_start_ticks=task_release_ticks,
            rework_duration_ticks=rework_ticks,
            early_completed_end_ticks=early_end_ticks,
            skill_blackout_windows=tuple(skill_blackouts),
        )
