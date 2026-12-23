"""Optional Gemini-powered Management Assistant grounded strictly in backend tools."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

import httpx

from chiller_optimizer.assistant.tools import AssistantToolchain
from chiller_optimizer.models import OrdersDataset

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"


@dataclass(frozen=True)
class AssistantResponse:
    """Structured, grounded response returned by ``ManagementAssistant``."""

    intent: str
    tool_name: str
    answer: str
    tool_data: dict[str, Any]
    assistant_mode: str  # "groq", "gemini", or "deterministic"
    grounded: bool = True


QUESTION_STARTS = ("what", "when", "who", "which", "how", "where", "is ", "are ", "show", "list")
HELP_TEXT = (
    "I can answer questions about this plan. Try: 'What is the main bottleneck?', "
    "'Why is ORD-103 delayed?', 'When is ORD-104 due?' or 'Who can do thermal sizing?'"
)


def _route_intent(question: str, orders_dataset: OrdersDataset) -> tuple[str, dict[str, Any]]:
    lower = question.lower()
    if any(k in lower for k in ("infeasib", "impossible", "no solution", "cannot solve")):
        return "explain_infeasibility", {}
    if any(k in lower for k in ("bottleneck", "single point", "constraint")):
        return "explain_bottleneck", {}
    if any(k in lower for k in ("mitigat", "recommend", "alternative", "overtime", "subcontract")):
        return "compare_mitigation_alternatives", {}
    if any(k in lower for k in ("workload", "utilization", "busy", "capacity")):
        return "summarize_engineer_workload", {}
    if any(k in lower for k in ("change", "compar", "slip", "before", "after")):
        return "explain_schedule_changes", {}
    if any(k in lower for k in ("delay", "late", "tardy", "why")):
        for order in orders_dataset.orders:
            if re.search(rf"\b{re.escape(order.order_id)}\b", question, re.IGNORECASE):
                return "explain_order_delay", {"order_id": order.order_id}
        m_ord = re.search(r"\b([A-Za-z]+-\d+)\b", question)
        if m_ord:
            return "explain_order_delay", {"order_id": m_ord.group(1).upper()}
        return "explain_schedule_changes", {}
    if lower.rstrip().endswith("?") or lower.startswith(QUESTION_STARTS):
        return "look_up_facts", {"question": question}
    return "propose_disruption_event", {"text": question}


def _format_deterministic_answer(tool_name: str, data: dict[str, Any]) -> str:
    if tool_name == "explain_order_delay":
        if not data.get("found"):
            return data.get("message", "Order not found.")
        s = data["order_summary"]
        return (
            f"{s['order_id']} ({s['chiller_type']}, weight {s['priority_weight']}) is due Day "
            f"{s['due_day']} and finishes Day {s['completion_day']} "
            f"(tardiness: {s['tardiness_days']}d, weighted: {s['weighted_tardiness_days']}d, "
            f"status: {data['solver_status']})."
        )
    if tool_name == "look_up_facts":
        return " ".join(data["facts"]) or HELP_TEXT
    if tool_name == "summarize_engineer_workload":
        rows = data.get("engineers", [])
        summary = "; ".join(
            f"{r['engineer_id']} {r['name']}: {r.get('utilization_after_pct', r.get('utilization_pct', 0))}%"
            for r in rows
        )
        return f"Engineer workload ({data['solver_status']}): {summary}."
    if tool_name == "explain_bottleneck":
        primary = data["primary"]
        if primary:
            who = " and ".join(f"{r['engineer_id']} {r['name']}" for r in primary)
            text = (
                f"Primary bottleneck: {who}. One more engineer with the same skills would cut "
                f"weighted tardiness from {data['weighted_tardiness_days']:g}d to "
                f"{primary[0]['weighted_tardiness_with_extra']:g}d."
            )
        else:
            text = "No engineer is a bottleneck: adding capacity would not reduce tardiness."
        points = data.get("single_points_of_failure", [])
        return " ".join([text, *(f"Single point of failure: {p}" for p in points)])
    if tool_name == "explain_schedule_changes":
        if not data.get("has_disruption"):
            return (
                f"No disruption events active. Baseline status={data['baseline_status']}, "
                f"weighted tardiness={data['baseline_weighted_tardiness_days']}d."
            )
        return (
            f"Weighted tardiness changed from {data['weighted_tardiness_before']}d to "
            f"{data['weighted_tardiness_after']}d (delta {data['weighted_tardiness_delta']}d). "
            f"Delayed: {data['orders_delayed']}, improved: {data['orders_improved']}."
        )
    if tool_name == "explain_infeasibility":
        return (
            f"Solver status is {data['solver_status']} "
            f"(feasible={data['is_feasible']}): {data['message']}"
        )
    if tool_name == "compare_mitigation_alternatives":
        recs = data.get("recommendations", [])
        if not recs:
            return data.get("message", "No mitigation recommendations available.")
        items = "; ".join(
            f"{r['recommendation_id']} [{r['category']}] {r['proposed_action']} -> {r['expected_benefit']} "
            f"({r['approval_status']})"
            for r in recs
        )
        return f"Mitigation alternatives (all PENDING_APPROVAL): {items}"
    if tool_name == "propose_disruption_event":
        if data.get("approval_status") == "REJECTED_INVALID":
            return HELP_TEXT
        count = len(data.get("batch", {}).get("events", []))
        return (
            f"Proposed {count} validated event(s) (PENDING_APPROVAL, parser={data['parser_mode']}). "
            "Review before running CP-SAT."
        )
    return json.dumps(data)


def _synthesize_with_groq(
    question: str,
    tool_name: str,
    tool_data: dict[str, Any],
    api_key: str,
    model_name: str,
) -> str:
    prompt = (
        "You are a concise industrial engineering planning assistant.\n"
        "Answer ONLY using the verified backend tool JSON below.\n"
        "NEVER invent schedule assignments, numbers, employee skills, or approvals.\n\n"
        f"Question: {question}\n"
        f"Tool called: {tool_name}\n"
        f"Verified tool data: {json.dumps(tool_data)}"
    )
    body = {
        "model": model_name,
        "temperature": 0.0,
        "messages": [{"role": "user", "content": prompt}],
    }
    headers = {"Authorization": f"Bearer {api_key}"}
    with httpx.Client(timeout=20.0) as client:
        resp = client.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers=headers,
            json=body,
        )
        resp.raise_for_status()
        payload = resp.json()
    return str(payload["choices"][0]["message"]["content"]).strip()


def _synthesize_with_gemini(
    question: str,
    tool_name: str,
    tool_data: dict[str, Any],
    api_key: str,
    model_name: str,
) -> str:
    prompt = (
        "You are a concise industrial engineering planning assistant.\n"
        "Answer ONLY using the verified backend tool JSON below.\n"
        "NEVER invent schedule assignments, numbers, employee skills, or approvals.\n\n"
        f"Question: {question}\n"
        f"Tool called: {tool_name}\n"
        f"Verified tool data: {json.dumps(tool_data)}"
    )
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model_name}:generateContent?key={api_key}"
    )
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.0},
    }
    with httpx.Client(timeout=20.0) as client:
        resp = client.post(url, json=body)
        resp.raise_for_status()
        payload = resp.json()
    return str(payload["candidates"][0]["content"]["parts"][0]["text"]).strip()


class ManagementAssistant:
    """Routes management questions to validated backend tools and formats grounded answers."""

    def ask(
        self,
        question: str,
        orders_dataset: OrdersDataset,
        toolchain: AssistantToolchain,
        *,
        api_key: str | None = None,
        groq_api_key: str | None = None,
        model_name: str | None = None,
    ) -> AssistantResponse:
        tool_name, kwargs = _route_intent(question, orders_dataset)
        tool_fn = getattr(toolchain, tool_name)
        tool_data = tool_fn(**kwargs)

        effective_groq_key = (
            groq_api_key if groq_api_key is not None else os.getenv("GROQ_API_KEY", "").strip()
        )
        effective_gemini_key = (
            api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "").strip()
        )
        effective_groq_model = model_name or os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL)
        effective_gemini_model = model_name or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)

        answer: str | None = None
        mode = "deterministic"

        if effective_groq_key:
            try:
                answer = _synthesize_with_groq(
                    question, tool_name, tool_data, effective_groq_key, effective_groq_model
                )
                mode = "groq"
            except Exception:
                answer = None

        if answer is None and effective_gemini_key:
            try:
                answer = _synthesize_with_gemini(
                    question, tool_name, tool_data, effective_gemini_key, effective_gemini_model
                )
                mode = "gemini"
            except Exception:
                answer = None

        if answer is None:
            answer = _format_deterministic_answer(tool_name, tool_data)
            mode = "deterministic"

        return AssistantResponse(
            intent=tool_name,
            tool_name=tool_name,
            answer=answer,
            tool_data=tool_data,
            assistant_mode=mode,
            grounded=True,
        )
