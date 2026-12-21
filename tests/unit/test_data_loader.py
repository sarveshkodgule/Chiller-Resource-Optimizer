"""Phase 0 automated tests for JSON data loading, validation, and CLI."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from chiller_optimizer.cli import main as cli_main
from chiller_optimizer.data_loader import load_disruption, load_engineers, load_orders
from chiller_optimizer.models import CANONICAL_SKILLS, DataValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"
DISRUPTION_PATH = DATA_DIR / "scenario2_disruption.json"


def _write_json(directory: Path, filename: str, payload: Any) -> Path:
    target = directory / filename
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return target


class TestDataLoader(unittest.TestCase):
    """Unit tests covering A1-01, A1-02, A1-03, and boundary error paths."""

    def setUp(self) -> None:
        self.base_orders: dict[str, Any] = json.loads(ORDERS_PATH.read_text(encoding="utf-8"))
        self.base_engineers: dict[str, Any] = json.loads(ENGINEERS_PATH.read_text(encoding="utf-8"))
        self.base_disruption: dict[str, Any] = json.loads(
            DISRUPTION_PATH.read_text(encoding="utf-8")
        )

    def test_a1_01_load_source_json(self) -> None:
        orders_ds = load_orders(ORDERS_PATH)
        engineers_ds = load_engineers(ENGINEERS_PATH)

        self.assertEqual(orders_ds.scenario, "baseline")
        self.assertEqual(orders_ds.start_day, 1)
        self.assertEqual(len(orders_ds.orders), 4)
        self.assertEqual(
            [o.order_id for o in orders_ds.orders],
            ["ORD-101", "ORD-102", "ORD-103", "ORD-104"],
        )

        # Verify ORD-103 (500 TR Centrifugal) exact values from source brief.
        ord_103 = orders_ds.orders[2]
        self.assertEqual(ord_103.capacity_tr, 500)
        self.assertEqual(ord_103.priority_weight, 4)
        self.assertEqual(ord_103.due_day, 16)
        self.assertEqual(
            ord_103.task_durations_days,
            {
                "Thermal Sizing": 3.0,
                "3D CAD Modeling": 4.0,
                "Sheet Metal & Piping": 4.0,
                "Electrical & PLC": 3.0,
                "2D Manufacturing Drawings": 3.0,
            },
        )
        self.assertEqual(tuple(ord_103.task_durations_days.keys()), CANONICAL_SKILLS)

        # Verify engineers exact count and key restrictions.
        self.assertEqual(engineers_ds.secondary_skill_multiplier, 1.25)
        self.assertEqual(len(engineers_ds.engineers), 5)
        self.assertEqual(
            [e.engineer_id for e in engineers_ds.engineers],
            ["E1", "E2", "E3", "E4", "E5"],
        )
        rohan = engineers_ds.engineers[2]
        self.assertEqual(rohan.name, "Rohan")
        self.assertEqual(rohan.max_capacity_tr_by_skill, {"Thermal Sizing": 200})

    def test_a1_02_duplicate_order_id_rejected(self) -> None:
        payload = copy.deepcopy(self.base_orders)
        payload["orders"].append(copy.deepcopy(payload["orders"][0]))

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "orders_dup.json", payload)
            with self.assertRaisesRegex(DataValidationError, "duplicate order_id 'ORD-101'"):
                load_orders(path)

    def test_a1_02_duplicate_engineer_id_rejected(self) -> None:
        payload = copy.deepcopy(self.base_engineers)
        payload["engineers"].append(copy.deepcopy(payload["engineers"][0]))

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "engineers_dup.json", payload)
            with self.assertRaisesRegex(DataValidationError, "duplicate engineer_id 'E1'"):
                load_engineers(path)

    def test_a1_03_negative_duration_rejected(self) -> None:
        payload = copy.deepcopy(self.base_orders)
        payload["orders"][0]["task_durations_days"]["Thermal Sizing"] = -1

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "orders_neg.json", payload)
            with self.assertRaisesRegex(DataValidationError, "must be > 0"):
                load_orders(path)

    def test_zero_duration_rejected(self) -> None:
        payload = copy.deepcopy(self.base_orders)
        payload["orders"][1]["task_durations_days"]["3D CAD Modeling"] = 0

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "orders_zero.json", payload)
            with self.assertRaisesRegex(DataValidationError, "must be > 0"):
                load_orders(path)

    def test_non_half_day_duration_rejected(self) -> None:
        payload = copy.deepcopy(self.base_orders)
        payload["orders"][0]["task_durations_days"]["Thermal Sizing"] = 1.3

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "orders_bad_step.json", payload)
            with self.assertRaisesRegex(DataValidationError, "0.5-day increments"):
                load_orders(path)

    def test_unknown_skill_in_orders_rejected(self) -> None:
        payload = copy.deepcopy(self.base_orders)
        payload["orders"][0]["task_durations_days"]["Welding"] = 1

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "orders_bad_skill.json", payload)
            with self.assertRaisesRegex(DataValidationError, "unknown skill 'Welding'"):
                load_orders(path)

    def test_unknown_skill_in_engineers_rejected(self) -> None:
        payload = copy.deepcopy(self.base_engineers)
        payload["engineers"][0]["secondary_skills"].append("HVAC Sales")

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "engineers_bad_skill.json", payload)
            with self.assertRaisesRegex(DataValidationError, "unknown skill 'HVAC Sales'"):
                load_engineers(path)

    def test_missing_required_order_task_rejected(self) -> None:
        payload = copy.deepcopy(self.base_orders)
        del payload["orders"][0]["task_durations_days"]["2D Manufacturing Drawings"]

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "orders_missing_task.json", payload)
            with self.assertRaisesRegex(
                DataValidationError,
                "missing required task durations for: 2D Manufacturing Drawings",
            ):
                load_orders(path)

    def test_missing_required_field_rejected(self) -> None:
        payload = copy.deepcopy(self.base_orders)
        del payload["orders"][0]["due_day"]

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "orders_missing_field.json", payload)
            with self.assertRaisesRegex(DataValidationError, "missing required field 'due_day'"):
                load_orders(path)

    def test_boolean_rejected_as_numeric(self) -> None:
        payload = copy.deepcopy(self.base_orders)
        payload["orders"][0]["priority_weight"] = True

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "orders_bool.json", payload)
            with self.assertRaisesRegex(DataValidationError, "must be a positive integer"):
                load_orders(path)

    def test_overlapping_primary_and_secondary_skills_rejected(self) -> None:
        payload = copy.deepcopy(self.base_engineers)
        payload["engineers"][0]["secondary_skills"] = ["Thermal Sizing"]

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "engineers_overlap.json", payload)
            with self.assertRaisesRegex(
                DataValidationError,
                "skills cannot be both primary and secondary: Thermal Sizing",
            ):
                load_engineers(path)

    def test_missing_file_rejected(self) -> None:
        missing = Path("non_existent_orders_file.json")
        with self.assertRaisesRegex(DataValidationError, "Input file not found"):
            load_orders(missing)

    def test_invalid_json_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "broken.json"
            bad.write_text("{not valid json", encoding="utf-8")
            with self.assertRaisesRegex(DataValidationError, "Invalid JSON"):
                load_orders(bad)

    def test_cli_help_exits_zero(self) -> None:
        with self.assertRaises(SystemExit) as ctx:
            cli_main(["--help"])
        self.assertEqual(ctx.exception.code, 0)

    def test_load_scenario2_disruption_json(self) -> None:
        orders_ds = load_orders(ORDERS_PATH)
        engineers_ds = load_engineers(ENGINEERS_PATH)
        disruption_ds = load_disruption(
            DISRUPTION_PATH,
            existing_order_ids={o.order_id for o in orders_ds.orders},
            valid_engineer_ids={e.engineer_id for e in engineers_ds.engineers},
        )

        self.assertEqual(disruption_ds.scenario, "disruption")
        self.assertEqual(disruption_ds.replan_start_day, 3)
        self.assertEqual(disruption_ds.freeze_completed_through_day, 2)
        self.assertEqual(len(disruption_ds.leave_windows), 1)
        leave = disruption_ds.leave_windows[0]
        self.assertEqual(leave.engineer_id, "E1")
        self.assertEqual((leave.start_day, leave.end_day), (3, 5))

        self.assertEqual(len(disruption_ds.added_orders), 1)
        ord_105 = disruption_ds.added_orders[0]
        self.assertEqual(ord_105.order_id, "ORD-105")
        self.assertEqual(ord_105.capacity_tr, 80)
        self.assertEqual(ord_105.priority_weight, 4)
        self.assertEqual(ord_105.due_day, 11)
        self.assertEqual(
            ord_105.task_durations_days,
            {
                "Thermal Sizing": 1.0,
                "3D CAD Modeling": 2.0,
                "Sheet Metal & Piping": 1.0,
                "Electrical & PLC": 1.0,
                "2D Manufacturing Drawings": 1.0,
            },
        )

    def test_disruption_duplicate_existing_order_id_rejected(self) -> None:
        payload = copy.deepcopy(self.base_disruption)
        payload["added_orders"][0]["order_id"] = "ORD-101"

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "disruption_dup.json", payload)
            with self.assertRaisesRegex(DataValidationError, "duplicate order_id 'ORD-101'"):
                load_disruption(path, existing_order_ids={"ORD-101"})

    def test_disruption_unknown_engineer_leave_rejected(self) -> None:
        payload = copy.deepcopy(self.base_disruption)
        payload["leave_windows"][0]["engineer_id"] = "E99"

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "disruption_bad_eng.json", payload)
            with self.assertRaisesRegex(DataValidationError, "unknown engineer_id 'E99'"):
                load_disruption(path, valid_engineer_ids={"E1", "E2", "E3", "E4", "E5"})

    def test_disruption_invalid_leave_range_rejected(self) -> None:
        payload = copy.deepcopy(self.base_disruption)
        payload["leave_windows"][0]["start_day"] = 6
        payload["leave_windows"][0]["end_day"] = 4

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "disruption_bad_range.json", payload)
            with self.assertRaisesRegex(DataValidationError, "cannot be earlier than start_day"):
                load_disruption(path)

    def test_disruption_invalid_freeze_day_rejected(self) -> None:
        payload = copy.deepcopy(self.base_disruption)
        payload["freeze_completed_through_day"] = 3

        with tempfile.TemporaryDirectory() as tmp:
            path = _write_json(Path(tmp), "disruption_bad_freeze.json", payload)
            with self.assertRaisesRegex(
                DataValidationError, "must be less than 'replan_start_day'"
            ):
                load_disruption(path)

    def test_cli_validate_data_success(self) -> None:
        code = cli_main(
            [
                "validate-data",
                "--orders",
                str(ORDERS_PATH),
                "--engineers",
                str(ENGINEERS_PATH),
                "--disruption",
                str(DISRUPTION_PATH),
            ]
        )
        self.assertEqual(code, 0)

    def test_cli_validate_data_failure_exit_code(self) -> None:
        payload = copy.deepcopy(self.base_orders)
        payload["orders"][0]["task_durations_days"]["Thermal Sizing"] = -1

        with tempfile.TemporaryDirectory() as tmp:
            bad_path = _write_json(Path(tmp), "orders_neg.json", payload)
            code = cli_main(
                [
                    "validate-data",
                    "--orders",
                    str(bad_path),
                    "--engineers",
                    str(ENGINEERS_PATH),
                ]
            )
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
