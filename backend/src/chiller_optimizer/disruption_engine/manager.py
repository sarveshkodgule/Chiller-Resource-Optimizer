"""EventManager maintaining an immutable append-only disruption audit log."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from chiller_optimizer.disruption_engine.events import (
    DisruptionEvent,
    DisruptionEventBatch,
    EventAuditEntry,
)


class EventManager:
    """Tracks validated, applied, and rejected disruption events for auditability."""

    def __init__(self) -> None:
        self._entries: list[EventAuditEntry] = []

    @property
    def history(self) -> tuple[EventAuditEntry, ...]:
        """Return an immutable snapshot of the audit log."""
        return tuple(self._entries)

    def record_event(
        self,
        *,
        scenario_id: str,
        cutoff_day: int,
        event: DisruptionEvent,
        status: str,
        message: str,
    ) -> EventAuditEntry:
        """Append one immutable audit entry for a typed event."""
        entry = EventAuditEntry(
            sequence=len(self._entries) + 1,
            scenario_id=scenario_id,
            cutoff_day=cutoff_day,
            event_id=event.event_id,
            event_type=event.event_type.value,
            status=status,
            message=message,
            payload=dict(event.payload),
        )
        self._entries.append(entry)
        return entry

    def record_batch(
        self,
        batch: DisruptionEventBatch,
        *,
        status: str = "VALIDATED",
        message: str = "Event passed validation.",
    ) -> tuple[EventAuditEntry, ...]:
        """Record every event in a validated batch in sequence order."""
        return tuple(
            self.record_event(
                scenario_id=batch.scenario_id,
                cutoff_day=batch.cutoff_day,
                event=event,
                status=status,
                message=message,
            )
            for event in batch.events
        )

    def record_rejection(
        self,
        *,
        scenario_id: str,
        cutoff_day: int,
        event_id: str,
        event_type: str,
        message: str,
        payload: dict[str, Any] | None = None,
    ) -> EventAuditEntry:
        """Record a rejected event without modifying existing history."""
        entry = EventAuditEntry(
            sequence=len(self._entries) + 1,
            scenario_id=scenario_id,
            cutoff_day=cutoff_day,
            event_id=event_id,
            event_type=event_type,
            status="REJECTED",
            message=message,
            payload=dict(payload or {}),
        )
        self._entries.append(entry)
        return entry

    def export_audit_log_json(self, output_path: Path) -> Path:
        """Write the complete audit log to JSON."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        payload = [asdict(entry) for entry in self._entries]
        output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return output_path
