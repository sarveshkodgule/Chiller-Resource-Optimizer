"""Phase D1 unit tests for event models, validation, and audit history (D33)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from chiller_optimizer.cli import main as cli_main
from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.disruption_engine import (
    EventManager,
    EventType,
    EventValidationError,
    EventValidator,
    load_event_batch,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"
EVENTS_S2_PATH = DATA_DIR / "events_scenario2.json"


def _write_json(tmp: Path, name: str, payload: Any) -> Path:
    path = tmp / name
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


class TestEventEnginePhaseD1(unittest.TestCase):
    """Covers EventType catalog, strict EventValidator, D33 audit history, and CLI."""

    def setUp(self) -> None:
        self.orders_ds = load_orders(ORDERS_PATH)
        self.engineers_ds = load_engineers(ENGINEERS_PATH)
        self.order_ids = {o.order_id for o in self.orders_ds.orders}
        self.engineer_ids = {e.engineer_id for e in self.engineers_ds.engineers}

    def test_all_30_atomic_event_types_defined(self) -> None:
        self.assertEqual(len(EventType), 30)

    def test_load_events_scenario2_json(self) -> None:
        batch = load_event_batch(
            EVENTS_S2_PATH,
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
        )
        self.assertEqual(batch.scenario_id, "scenario2_original")
        self.assertEqual(batch.cutoff_day, 3)
        self.assertEqual(len(batch.events), 2)
        self.assertEqual(batch.events[0].event_type, EventType.ENGINEER_LEAVE)
        self.assertEqual(batch.events[1].event_type, EventType.NEW_ORDER)
        self.assertEqual(batch.events[1].payload["order_id"], "ORD-105")

    def test_unknown_event_type_rejected(self) -> None:
        raw = {
            "scenario_id": "bad_type",
            "cutoff_day": 3,
            "events": [{"event_type": "METEOR_STRIKE", "day": 4}],
        }
        validator = EventValidator()
        with self.assertRaisesRegex(EventValidationError, "unknown event_type 'METEOR_STRIKE'"):
            validator.validate_batch_dict(raw)

    def test_unsupported_event_type_fails_closed(self) -> None:
        raw = {
            "scenario_id": "restricted",
            "cutoff_day": 3,
            "events": [
                {
                    "event_type": "ORDER_CANCELLED",
                    "order_id": "ORD-101",
                }
            ],
        }
        validator = EventValidator(
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
            supported_event_types=frozenset({EventType.ENGINEER_LEAVE}),
        )
        with self.assertRaisesRegex(EventValidationError, "not yet supported in this phase"):
            validator.validate_batch_dict(raw)

    def test_invalid_leave_range_and_unknown_engineer_rejected(self) -> None:
        validator = EventValidator(
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
        )
        bad_range = {
            "scenario_id": "bad_range",
            "cutoff_day": 3,
            "events": [
                {"event_type": "ENGINEER_LEAVE", "engineer_id": "E1", "start_day": 6, "end_day": 4}
            ],
        }
        with self.assertRaisesRegex(EventValidationError, "cannot be earlier than start_day"):
            validator.validate_batch_dict(bad_range)

        bad_eng = {
            "scenario_id": "bad_eng",
            "cutoff_day": 3,
            "events": [
                {"event_type": "ENGINEER_LEAVE", "engineer_id": "E99", "start_day": 3, "end_day": 5}
            ],
        }
        with self.assertRaisesRegex(EventValidationError, "unknown engineer_id 'E99'"):
            validator.validate_batch_dict(bad_eng)

    def test_duplicate_order_id_rejected(self) -> None:
        validator = EventValidator(
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
        )
        raw = {
            "scenario_id": "dup_ord",
            "cutoff_day": 3,
            "events": [
                {
                    "event_type": "NEW_ORDER",
                    "order_id": "ORD-101",
                    "chiller_type": "Dup",
                    "capacity_tr": 50,
                    "priority_weight": 2,
                    "due_day": 10,
                    "task_durations": {
                        "Thermal Sizing": 1,
                        "3D CAD Modeling": 1,
                        "Sheet Metal & Piping": 1,
                        "Electrical & PLC": 1,
                        "2D Manufacturing Drawings": 1,
                    },
                }
            ],
        }
        with self.assertRaisesRegex(EventValidationError, "duplicate order_id 'ORD-101'"):
            validator.validate_batch_dict(raw)

    def test_combined_multi_event_batch_validated(self) -> None:
        raw = {
            "scenario_id": "combo_01",
            "cutoff_day": 3,
            "events": [
                {"event_type": "ENGINEER_LEAVE", "engineer_id": "E1", "start_day": 3, "end_day": 4},
                {"event_type": "TASK_DURATION_INCREASED", "order_id": "ORD-102", "task_name": "3D CAD Modeling", "delta_days": 1.0},
                {"event_type": "ORDER_DUE_DATE_CHANGED", "order_id": "ORD-103", "due_day": 18},
                {"event_type": "OVERTIME_APPROVED", "engineer_id": "E2", "start_day": 3, "end_day": 5, "extra_capacity_days": 0.5},
            ],
        }
        batch = EventValidator(
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
        ).validate_batch_dict(raw)
        self.assertEqual(len(batch.events), 4)

    def test_d33_event_manager_retains_immutable_audit_history(self) -> None:
        batch = load_event_batch(
            EVENTS_S2_PATH,
            existing_order_ids=self.order_ids,
            valid_engineer_ids=self.engineer_ids,
        )
        manager = EventManager()
        manager.record_batch(batch, status="VALIDATED")
        manager.record_rejection(
            scenario_id="bad_batch",
            cutoff_day=3,
            event_id="BAD-1",
            event_type="UNKNOWN",
            message="Unknown event type",
        )

        self.assertEqual(len(manager.history), 3)
        self.assertEqual([e.sequence for e in manager.history], [1, 2, 3])
        self.assertEqual(manager.history[2].status, "REJECTED")

        with tempfile.TemporaryDirectory() as tmp:
            out_path = manager.export_audit_log_json(Path(tmp) / "audit.json")
            data = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(len(data), 3)
            self.assertEqual(data[0]["event_id"], "S2-E001")
            self.assertEqual(data[2]["status"], "REJECTED")

    def test_cli_validate_events_success_and_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            audit_path = Path(tmp) / "audit.json"
            ok_code = cli_main(
                [
                    "validate-events",
                    "--events",
                    str(EVENTS_S2_PATH),
                    "--orders",
                    str(ORDERS_PATH),
                    "--engineers",
                    str(ENGINEERS_PATH),
                    "--audit-out",
                    str(audit_path),
                ]
            )
            self.assertEqual(ok_code, 0)
            self.assertTrue(audit_path.exists())

            bad_file = _write_json(
                Path(tmp),
                "bad_events.json",
                {"scenario_id": "x", "cutoff_day": 3, "events": [{"event_type": "NOPE"}]},
            )
            bad_code = cli_main(
                [
                    "validate-events",
                    "--events",
                    str(bad_file),
                    "--orders",
                    str(ORDERS_PATH),
                    "--engineers",
                    str(ENGINEERS_PATH),
                ]
            )
            self.assertEqual(bad_code, 1)


if __name__ == "__main__":
    unittest.main()
