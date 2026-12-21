"""Unit tests for the fail-closed natural-language disruption parser."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.disruption_engine import (
    EventType,
    EventValidationError,
    parse_disruption_text,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"


class TestNLPDisruptionParser(unittest.TestCase):
    """Covers deterministic fallback, mocked Gemini LLM, and fail-closed validation."""

    def setUp(self) -> None:
        self.orders_ds = load_orders(ORDERS_PATH)
        self.engineers_ds = load_engineers(ENGINEERS_PATH)

    def test_deterministic_leave_and_cancel_batch(self) -> None:
        res = parse_disruption_text(
            "Anil is on emergency leave Days 3-5 and cancel ORD-104",
            self.orders_ds,
            self.engineers_ds,
            cutoff_day=3,
            groq_api_key="",
            api_key="",
        )
        self.assertEqual(res.parser_mode, "deterministic")
        events = res.batch_dict["events"]
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["event_type"], EventType.ENGINEER_LEAVE.value)
        self.assertEqual(events[0]["engineer_id"], "E1")
        self.assertEqual((events[0]["start_day"], events[0]["end_day"]), (3, 5))
        self.assertEqual(events[1]["event_type"], EventType.ORDER_CANCELLED.value)
        self.assertEqual(events[1]["order_id"], "ORD-104")

    def test_deterministic_multi_leave_and_holiday_and_overtime(self) -> None:
        res = parse_disruption_text(
            "E1 and E5 on leave Days 4-5; holiday on Day 6; approve 0.5 day overtime for E2 Days 3-8",
            self.orders_ds,
            self.engineers_ds,
            groq_api_key="",
            api_key="",
        )
        types = [e["event_type"] for e in res.batch_dict["events"]]
        self.assertEqual(
            types,
            [
                EventType.MULTIPLE_ENGINEER_LEAVE.value,
                EventType.WORKING_DAY_CANCELLED.value,
                EventType.OVERTIME_APPROVED.value,
            ],
        )

    def test_deterministic_due_priority_rework_duration_new_order(self) -> None:
        text = (
            "Move ORD-103 due date to Day 20; "
            "Increase ORD-104 priority to 5; "
            "Add 1.5 days rework to ORD-103 Electrical; "
            "Increase ORD-102 CAD by 1 day; "
            "Add new critical 80 TR rush order ORD-105 due Day 11"
        )
        res = parse_disruption_text(text, self.orders_ds, self.engineers_ds, groq_api_key="", api_key="")
        types = [e["event_type"] for e in res.batch_dict["events"]]
        self.assertEqual(
            types,
            [
                EventType.ORDER_DUE_DATE_CHANGED.value,
                EventType.ORDER_PRIORITY_CHANGED.value,
                EventType.REWORK_TASK_ADDED.value,
                EventType.TASK_DURATION_INCREASED.value,
                EventType.NEW_ORDER.value,
            ],
        )

    def test_unrecognized_text_fails_closed(self) -> None:
        with self.assertRaisesRegex(EventValidationError, "Could not parse any supported"):
            parse_disruption_text(
                "Hello world, what is the weather today?",
                self.orders_ds,
                self.engineers_ds,
                api_key="",
            )

    def test_mocked_gemini_valid_output_passes_validator(self) -> None:
        fake_payload = {
            "scenario_id": "gemini_test",
            "cutoff_day": 3,
            "description": "Anil leave",
            "events": [
                {
                    "event_type": "ENGINEER_LEAVE",
                    "engineer_id": "E1",
                    "start_day": 3,
                    "end_day": 5,
                    "reason": "Emergency leave",
                }
            ],
        }
        with patch(
            "chiller_optimizer.disruption_engine.nlp_parser._parse_with_gemini",
            return_value=fake_payload,
        ):
            res = parse_disruption_text(
                "Anil on leave Days 3-5",
                self.orders_ds,
                self.engineers_ds,
                groq_api_key="",
                api_key="fake-test-key",
            )
        self.assertEqual(res.parser_mode, "gemini")
        self.assertEqual(res.batch_dict["events"][0]["engineer_id"], "E1")

    def test_mocked_gemini_hallucinated_event_rejected_by_validator(self) -> None:
        bad_payload = {
            "scenario_id": "gemini_hallucination",
            "cutoff_day": 3,
            "events": [
                {
                    "event_type": "MAGICALLY_FINISH_ALL_ORDERS",
                    "day": 1,
                }
            ],
        }
        with patch(
            "chiller_optimizer.disruption_engine.nlp_parser._parse_with_gemini",
            return_value=bad_payload,
        ):
            with self.assertRaisesRegex(
                EventValidationError, "unknown event_type 'MAGICALLY_FINISH_ALL_ORDERS'"
            ):
                parse_disruption_text(
                    "Finish everything now",
                    self.orders_ds,
                    self.engineers_ds,
                    groq_api_key="",
                    api_key="fake-test-key",
                )

    def test_gemini_http_error_falls_back_safely_without_leaking_key(self) -> None:
        secret = "AIzaFakeSecretKeyForTesting"
        with patch(
            "chiller_optimizer.disruption_engine.nlp_parser._parse_with_gemini",
            side_effect=RuntimeError(f"400 Bad Request for url ...?key={secret}"),
        ):
            res = parse_disruption_text(
                "Anil is on leave Days 3-5 and cancel ORD-104",
                self.orders_ds,
                self.engineers_ds,
                groq_api_key="",
                api_key=secret,
            )
        self.assertEqual(res.parser_mode, "deterministic")
        self.assertEqual(len(res.batch_dict["events"]), 2)
        self.assertFalse(any(secret in w for w in res.warnings))

    def test_mocked_groq_valid_output_and_error_fallback(self) -> None:
        fake_payload = {
            "scenario_id": "groq_test",
            "cutoff_day": 3,
            "description": "Anil leave",
            "events": [
                {
                    "event_type": "ENGINEER_LEAVE",
                    "engineer_id": "E1",
                    "start_day": 3,
                    "end_day": 5,
                    "reason": "Emergency leave",
                }
            ],
        }
        with patch(
            "chiller_optimizer.disruption_engine.nlp_parser._parse_with_groq",
            return_value=fake_payload,
        ):
            res = parse_disruption_text(
                "Anil on leave Days 3-5",
                self.orders_ds,
                self.engineers_ds,
                groq_api_key="gsk_fake_test_key",
                api_key="",
            )
        self.assertEqual(res.parser_mode, "groq")
        self.assertEqual(res.batch_dict["events"][0]["engineer_id"], "E1")

        secret = "gsk_fake_secret_value"
        with patch(
            "chiller_optimizer.disruption_engine.nlp_parser._parse_with_groq",
            side_effect=RuntimeError(f"401 Unauthorized {secret}"),
        ):
            res_fb = parse_disruption_text(
                "Anil is on leave Days 3-5",
                self.orders_ds,
                self.engineers_ds,
                groq_api_key=secret,
                api_key="",
            )
        self.assertEqual(res_fb.parser_mode, "deterministic")
        self.assertEqual(len(res_fb.batch_dict["events"]), 1)
        self.assertFalse(any(secret in w for w in res_fb.warnings))


if __name__ == "__main__":
    unittest.main()
