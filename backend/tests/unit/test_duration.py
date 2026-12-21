"""Phase 1 unit tests for duration calculation and half-day tick conversion."""

from __future__ import annotations

import unittest

from chiller_optimizer.duration import (
    TICKS_PER_DAY,
    calculate_task_duration_days,
    calculate_task_duration_ticks,
    days_to_ticks,
    ticks_to_days,
)


class TestDuration(unittest.TestCase):
    """Covers A1-04, A1-05, A1-06, A1-07, and invalid-input edge cases."""

    def test_a1_04_primary_skill_duration_unchanged(self) -> None:
        for primary_days in (1.0, 1.5, 2.0, 3.0, 4.0):
            with self.subTest(primary_days=primary_days):
                self.assertEqual(
                    calculate_task_duration_days(primary_days, is_secondary_skill=False),
                    primary_days,
                )

    def test_a1_05_secondary_1_day_becomes_1_5_days(self) -> None:
        self.assertEqual(calculate_task_duration_days(1.0, is_secondary_skill=True), 1.5)
        self.assertEqual(calculate_task_duration_ticks(1.0, is_secondary_skill=True), 3)

    def test_a1_06_secondary_2_days_becomes_2_5_days(self) -> None:
        self.assertEqual(calculate_task_duration_days(2.0, is_secondary_skill=True), 2.5)
        self.assertEqual(calculate_task_duration_ticks(2.0, is_secondary_skill=True), 5)

    def test_a1_07_secondary_3_days_becomes_4_0_days(self) -> None:
        self.assertEqual(calculate_task_duration_days(3.0, is_secondary_skill=True), 4.0)
        self.assertEqual(calculate_task_duration_ticks(3.0, is_secondary_skill=True), 8)

    def test_secondary_4_days_exact_5_0_days(self) -> None:
        self.assertEqual(calculate_task_duration_days(4.0, is_secondary_skill=True), 5.0)
        self.assertEqual(calculate_task_duration_ticks(4.0, is_secondary_skill=True), 10)

    def test_tick_conversion_round_trip(self) -> None:
        self.assertEqual(TICKS_PER_DAY, 2)
        for days in (0.5, 1.0, 1.5, 2.5, 4.0):
            self.assertEqual(ticks_to_days(days_to_ticks(days)), days)

    def test_invalid_durations_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            days_to_ticks(0)
        with self.assertRaises(ValueError):
            days_to_ticks(-1)
        with self.assertRaises(ValueError):
            days_to_ticks(1.3)
        with self.assertRaises(ValueError):
            days_to_ticks(True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ticks_to_days(-1)
        with self.assertRaises(ValueError):
            calculate_task_duration_days(
                1.0, is_secondary_skill=True, secondary_multiplier=0.9
            )


if __name__ == "__main__":
    unittest.main()
