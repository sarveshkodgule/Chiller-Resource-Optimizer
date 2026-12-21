"""Immutable PlanningDataUpdater for Phase D2 core disruption events."""

from __future__ import annotations

from dataclasses import dataclass

from chiller_optimizer.disruption_engine.events import (
    DisruptionEvent,
    DisruptionEventBatch,
    EventType,
    EventValidationError,
)
from chiller_optimizer.disruption_engine.manager import EventManager
from chiller_optimizer.models import (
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


class PlanningDataUpdater:
    """Applies validated disruption events to produce a new ``PlanningState``.

    Input datasets are never mutated. Unsupported event types fail closed with
    ``EventValidationError``.
    """

    def __init__(
        self,
        *,
        supported_event_types: frozenset[EventType] = D2_SUPPORTED_EVENT_TYPES,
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
        applied: list[DisruptionEvent] = []

        for event in batch.events:
            if event.event_type not in self._supported:
                msg = (
                    f"Event '{event.event_id}' ({event.event_type.value}) is not yet "
                    "supported by PlanningDataUpdater in Phase D2."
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
            if event.event_type is EventType.ENGINEER_LEAVE:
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
                        reason=event.reason or "Leave",
                    )
                )
                applied_msg = (
                    f"Added leave for {eng_id} Days {payload['start_day']}-{payload['end_day']}."
                )

            elif event.event_type is EventType.MULTIPLE_ENGINEER_LEAVE:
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

            elif event.event_type is EventType.NEW_ORDER:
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
            else:
                raise EventValidationError(
                    f"Unhandled event_type '{event.event_type.value}'."
                )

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
        )
