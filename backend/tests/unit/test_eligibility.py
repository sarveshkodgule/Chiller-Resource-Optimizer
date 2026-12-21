"""Phase 1 unit tests for skill/capacity eligibility resolution."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from chiller_optimizer.cli import main as cli_main
from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.eligibility import (
    evaluate_eligibility,
    get_eligibility_matrix,
    get_eligible_engineers,
)
from chiller_optimizer.models import EligibilityReasonCode, Skill

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"
DISRUPTION_PATH = DATA_DIR / "scenario2_disruption.json"


class TestEligibility(unittest.TestCase):
    """Covers A1-08, A1-09, A1-10, E1 rules, and CLI diagnostics."""

    def setUp(self) -> None:
        self.orders_ds = load_orders(ORDERS_PATH)
        self.engineers_ds = load_engineers(ENGINEERS_PATH)
        self.orders_by_id = {o.order_id: o for o in self.orders_ds.orders}
        self.engineers_by_id = {e.engineer_id: e for e in self.engineers_ds.engineers}

    def test_a1_08_rohan_thermal_eligible_for_le_200_tr(self) -> None:
        rohan = self.engineers_by_id["E3"]
        for order_id, expected_days in (("ORD-101", 1.5), ("ORD-102", 2.5), ("ORD-104", 2.5)):
            with self.subTest(order_id=order_id):
                decision = evaluate_eligibility(
                    self.orders_by_id[order_id],
                    Skill.THERMAL_SIZING,
                    rohan,
                    secondary_multiplier=self.engineers_ds.secondary_skill_multiplier,
                )
                self.assertTrue(decision.eligible)
                self.assertTrue(decision.is_secondary_skill)
                self.assertEqual(decision.duration_days, expected_days)
                self.assertEqual(decision.reason_code, EligibilityReasonCode.ELIGIBLE_SECONDARY)

    def test_a1_09_rohan_thermal_ineligible_for_500_tr(self) -> None:
        ord_103 = self.orders_by_id["ORD-103"]
        rohan = self.engineers_by_id["E3"]
        decision = evaluate_eligibility(ord_103, Skill.THERMAL_SIZING, rohan)

        self.assertFalse(decision.eligible)
        self.assertIsNone(decision.duration_days)
        self.assertIsNone(decision.duration_ticks)
        self.assertEqual(decision.reason_code, EligibilityReasonCode.INELIGIBLE_CAPACITY_EXCEEDED)

        eligible = get_eligible_engineers(ord_103, Skill.THERMAL_SIZING, self.engineers_ds)
        self.assertEqual([d.engineer_id for d in eligible], ["E1"])
        self.assertEqual(eligible[0].duration_days, 3.0)

    def test_a1_10_vikram_only_electrical_and_plc(self) -> None:
        ord_101 = self.orders_by_id["ORD-101"]
        vikram = self.engineers_by_id["E5"]

        for skill in Skill:
            with self.subTest(skill=skill):
                decision = evaluate_eligibility(ord_101, skill, vikram)
                if skill is Skill.ELECTRICAL_PLC:
                    self.assertTrue(decision.eligible)
                    self.assertFalse(decision.is_secondary_skill)
                    self.assertEqual(decision.reason_code, EligibilityReasonCode.ELIGIBLE_PRIMARY)
                else:
                    self.assertFalse(decision.eligible)
                    self.assertEqual(
                        decision.reason_code, EligibilityReasonCode.INELIGIBLE_NO_SKILL
                    )

    def test_anil_cannot_do_non_thermal_work(self) -> None:
        ord_102 = self.orders_by_id["ORD-102"]
        anil = self.engineers_by_id["E1"]

        for skill in Skill:
            with self.subTest(skill=skill):
                decision = evaluate_eligibility(ord_102, skill, anil)
                if skill is Skill.THERMAL_SIZING:
                    self.assertTrue(decision.eligible)
                    self.assertEqual(decision.duration_days, 2.0)
                else:
                    self.assertFalse(decision.eligible)
                    self.assertEqual(
                        decision.reason_code, EligibilityReasonCode.INELIGIBLE_NO_SKILL
                    )

    def test_eligibility_matrix_covers_all_engineers(self) -> None:
        ord_101 = self.orders_by_id["ORD-101"]
        matrix = get_eligibility_matrix(ord_101, Skill.THERMAL_SIZING, self.engineers_ds)
        self.assertEqual(len(matrix), 5)
        eligible_ids = [d.engineer_id for d in matrix if d.eligible]
        self.assertEqual(eligible_ids, ["E1", "E3"])

    def test_cli_diagnose_eligibility_ord_103_thermal(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(
                [
                    "diagnose-eligibility",
                    "--orders",
                    str(ORDERS_PATH),
                    "--engineers",
                    str(ENGINEERS_PATH),
                    "--disruption",
                    str(DISRUPTION_PATH),
                    "--order",
                    "ORD-103",
                    "--skill",
                    "Thermal Sizing",
                ]
            )
        output = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("E1 Anil", output)
        self.assertIn("ELIGIBLE_PRIMARY", output)
        self.assertIn("INELIGIBLE_CAPACITY_EXCEEDED", output)


if __name__ == "__main__":
    unittest.main()
