"""Unit tests for the tool-grounded Management Assistant and expanded mitigations."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from chiller_optimizer.assistant import AssistantToolchain, ManagementAssistant
from chiller_optimizer.data_loader import load_engineers, load_orders

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"


class TestManagementAssistant(unittest.TestCase):
    """Covers all 6 AssistantToolchain tools, deterministic & Gemini modes, and fallbacks."""

    def setUp(self) -> None:
        self.orders_ds = load_orders(DATA_DIR / "orders.json")
        self.engineers_ds = load_engineers(DATA_DIR / "engineers.json")
        s2_batch = json.loads((DATA_DIR / "events_scenario2.json").read_text(encoding="utf-8"))
        self.s2_events = s2_batch["events"]

    def test_bottleneck_question_uses_what_if_ranking(self) -> None:
        toolchain = AssistantToolchain(self.orders_ds, self.engineers_ds)
        reply = ManagementAssistant().ask(
            "What is the main bottleneck?",
            self.orders_ds,
            toolchain,
            api_key="",
            groq_api_key="",
        )
        self.assertEqual(reply.tool_name, "explain_bottleneck")
        self.assertIn("E1 Anil and E3 Rohan", reply.answer)
        self.assertIn("12.5d to 7.5d", reply.answer)

    def test_explain_order_delay_found_and_not_found(self) -> None:
        chain = AssistantToolchain(self.orders_ds, self.engineers_ds, events=self.s2_events)
        found = chain.explain_order_delay("ORD-103")
        self.assertTrue(found["found"])
        self.assertEqual(found["solver_status"], "OPTIMAL")
        self.assertEqual(found["order_summary"]["order_id"], "ORD-103")
        self.assertGreater(len(found["tasks"]), 0)
        self.assertIsNotNone(found["comparison"])

        missing = chain.explain_order_delay("ORD-999")
        self.assertFalse(missing["found"])

    def test_summarize_engineer_workload_baseline_and_disruption(self) -> None:
        base_chain = AssistantToolchain(self.orders_ds, self.engineers_ds)
        base_res = base_chain.summarize_engineer_workload()
        self.assertEqual(base_res["solver_status"], "OPTIMAL")
        self.assertEqual(len(base_res["engineers"]), 5)

        s2_chain = AssistantToolchain(self.orders_ds, self.engineers_ds, events=self.s2_events)
        s2_res = s2_chain.summarize_engineer_workload()
        self.assertEqual(s2_res["solver_status"], "OPTIMAL")
        self.assertEqual(len(s2_res["engineers"]), 5)
        self.assertIn("bottleneck_skills", s2_res)

    def test_propose_disruption_event_valid_and_invalid(self) -> None:
        chain = AssistantToolchain(self.orders_ds, self.engineers_ds)
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}):
            ok = chain.propose_disruption_event("Anil is on leave Days 3-5")
            self.assertTrue(ok["proposal_only"])
            self.assertEqual(ok["approval_status"], "PENDING_APPROVAL")
            self.assertEqual(len(ok["batch"]["events"]), 1)

            bad = chain.propose_disruption_event("unrelated random text")
            self.assertTrue(bad["proposal_only"])
            self.assertEqual(bad["approval_status"], "REJECTED_INVALID")
            self.assertIn("error", bad)

    def test_explain_schedule_changes_baseline_and_disruption(self) -> None:
        base_chain = AssistantToolchain(self.orders_ds, self.engineers_ds)
        base_res = base_chain.explain_schedule_changes()
        self.assertFalse(base_res["has_disruption"])
        self.assertEqual(base_res["baseline_weighted_tardiness_days"], 12.5)

        s2_chain = AssistantToolchain(self.orders_ds, self.engineers_ds, events=self.s2_events)
        s2_res = s2_chain.explain_schedule_changes()
        self.assertTrue(s2_res["has_disruption"])
        self.assertEqual(s2_res["weighted_tardiness_before"], 12.5)
        self.assertEqual(s2_res["weighted_tardiness_after"], 28.0)

    def test_explain_infeasibility(self) -> None:
        chain = AssistantToolchain(self.orders_ds, self.engineers_ds)
        res = chain.explain_infeasibility()
        self.assertTrue(res["is_feasible"])
        self.assertEqual(res["solver_status"], "OPTIMAL")

    def test_compare_mitigation_alternatives_all_pending_approval(self) -> None:
        chain = AssistantToolchain(
            self.orders_ds,
            self.engineers_ds,
            events=self.s2_events,
            run_simulations=True,
        )
        res = chain.compare_mitigation_alternatives()
        self.assertTrue(res["has_disruption"])
        recs = res["recommendations"]
        self.assertGreater(len(recs), 0)
        categories = {r["category"] for r in recs}
        self.assertIn("OVERTIME", categories)
        self.assertIn("SUBCONTRACTING", categories)
        self.assertIn("REASSIGNMENT", categories)
        self.assertIn("DUE_DATE", categories)
        self.assertTrue(all(r["approval_status"] == "PENDING_APPROVAL" for r in recs))

    def test_management_assistant_deterministic_routing(self) -> None:
        chain = AssistantToolchain(
            self.orders_ds,
            self.engineers_ds,
            events=self.s2_events,
            run_simulations=False,
        )
        assistant = ManagementAssistant()
        with patch.dict("os.environ", {"GROQ_API_KEY": "", "GEMINI_API_KEY": ""}):
            r_delay = assistant.ask("Why is ORD-103 delayed?", self.orders_ds, chain)
            self.assertEqual(r_delay.tool_name, "explain_order_delay")
            self.assertEqual(r_delay.assistant_mode, "deterministic")
            self.assertTrue(r_delay.grounded)
            self.assertIn("ORD-103", r_delay.answer)

            r_load = assistant.ask("Summarize engineer workload", self.orders_ds, chain)
            self.assertEqual(r_load.tool_name, "summarize_engineer_workload")

            r_mit = assistant.ask("Compare mitigation alternatives", self.orders_ds, chain)
            self.assertEqual(r_mit.tool_name, "compare_mitigation_alternatives")

            r_chg = assistant.ask("Explain schedule changes", self.orders_ds, chain)
            self.assertEqual(r_chg.tool_name, "explain_schedule_changes")

            r_inf = assistant.ask("Explain infeasibility", self.orders_ds, chain)
            self.assertEqual(r_inf.tool_name, "explain_infeasibility")

            r_prop = assistant.ask("Anil is on leave Days 3-5", self.orders_ds, chain)
            self.assertEqual(r_prop.tool_name, "propose_disruption_event")

    def test_management_assistant_gemini_mode_and_fallback(self) -> None:
        chain = AssistantToolchain(self.orders_ds, self.engineers_ds)
        assistant = ManagementAssistant()

        fake_resp = MagicMock()
        fake_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "Grounded Gemini summary."}]}}]
        }
        fake_resp.raise_for_status.return_value = None

        with patch("chiller_optimizer.assistant.management_assistant.httpx.Client") as mock_client:
            mock_client.return_value.__enter__.return_value.post.return_value = fake_resp
            res = assistant.ask(
                "Summarize engineer workload",
                self.orders_ds,
                chain,
                groq_api_key="",
                api_key="fake-test-key",
            )
            self.assertEqual(res.assistant_mode, "gemini")
            self.assertEqual(res.answer, "Grounded Gemini summary.")
            self.assertTrue(res.grounded)

        with patch("chiller_optimizer.assistant.management_assistant.httpx.Client") as mock_client:
            mock_client.return_value.__enter__.return_value.post.side_effect = RuntimeError("timeout")
            res = assistant.ask(
                "Summarize engineer workload",
                self.orders_ds,
                chain,
                groq_api_key="",
                api_key="fake-test-key",
            )
            self.assertEqual(res.assistant_mode, "deterministic")
            self.assertIn("Engineer workload", res.answer)

    def test_management_assistant_groq_mode(self) -> None:
        chain = AssistantToolchain(self.orders_ds, self.engineers_ds)
        assistant = ManagementAssistant()

        fake_resp = MagicMock()
        fake_resp.json.return_value = {
            "choices": [{"message": {"content": "Grounded Groq summary."}}]
        }
        fake_resp.raise_for_status.return_value = None

        with patch("chiller_optimizer.assistant.management_assistant.httpx.Client") as mock_client:
            mock_client.return_value.__enter__.return_value.post.return_value = fake_resp
            res = assistant.ask(
                "Summarize engineer workload",
                self.orders_ds,
                chain,
                groq_api_key="gsk_fake_test_key",
                api_key="",
            )
            self.assertEqual(res.assistant_mode, "groq")
            self.assertEqual(res.answer, "Grounded Groq summary.")
            self.assertTrue(res.grounded)


if __name__ == "__main__":
    unittest.main()
