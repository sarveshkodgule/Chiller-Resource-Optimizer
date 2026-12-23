"""Natural-language disruption parser (optional Gemini LLM + deterministic fallback).

Safety contract:
- LLM output is NEVER trusted directly. Every parsed event batch MUST pass
  ``EventValidator.validate_batch_dict(...)`` (fail closed).
- Uses ``GEMINI_API_KEY`` from the environment (no hardcoded secrets). When not
  configured, falls back honestly to a deterministic regex parser with
  ``parser_mode="deterministic"``.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

import httpx

from chiller_optimizer.disruption_engine.events import (
    ALL_EVENT_TYPES,
    EventType,
    EventValidationError,
)
from chiller_optimizer.disruption_engine.validator import EventValidator
from chiller_optimizer.models import CANONICAL_SKILLS, EngineersDataset, OrdersDataset

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"


@dataclass(frozen=True)
class ParsedEventResult:
    """Validated result returned by the natural-language parser."""

    batch_dict: dict[str, Any]
    parser_mode: str  # "groq", "gemini", or "deterministic"
    warnings: tuple[str, ...] = ()


def _match_engineer_ids(text: str, engineers_dataset: EngineersDataset) -> list[str]:
    """Match engineer IDs or names dynamically from the loaded dataset."""
    found: list[str] = []
    for eng in engineers_dataset.engineers:
        id_pat = re.compile(rf"\b{re.escape(eng.engineer_id)}\b", re.IGNORECASE)
        name_pat = re.compile(rf"\b{re.escape(eng.name)}\b", re.IGNORECASE)
        if id_pat.search(text) or name_pat.search(text):
            if eng.engineer_id not in found:
                found.append(eng.engineer_id)
    return found


def _match_order_id(text: str, orders_dataset: OrdersDataset) -> str | None:
    """Match an existing order ID dynamically from the loaded dataset."""
    for order in orders_dataset.orders:
        if re.search(rf"\b{re.escape(order.order_id)}\b", text, re.IGNORECASE):
            return order.order_id
    return None


def match_skill(text: str) -> str | None:
    """Match a canonical skill name or unambiguous keyword alias."""
    lower = text.lower()
    for skill in CANONICAL_SKILLS:
        if skill.lower() in lower:
            return skill
    aliases = (
        ("thermal", "Thermal Sizing"),
        ("cad", "3D CAD Modeling"),
        ("piping", "Sheet Metal & Piping"),
        ("sheet metal", "Sheet Metal & Piping"),
        ("electrical", "Electrical & PLC"),
        ("plc", "Electrical & PLC"),
        ("drawing", "2D Manufacturing Drawings"),
        ("drawings", "2D Manufacturing Drawings"),
    )
    for keyword, canonical in aliases:
        if re.search(rf"\b{re.escape(keyword)}\b", lower):
            return canonical
    return None


def _extract_day_range(clause: str) -> tuple[int, int] | None:
    m_range = re.search(
        r"\bdays?\s+(\d+)\s*(?:-|–|to|through)\s*(?:day\s*)?(\d+)\b",
        clause,
        re.IGNORECASE,
    )
    if m_range:
        return int(m_range.group(1)), int(m_range.group(2))
    m_single = re.search(r"\bday\s+(\d+)\b", clause, re.IGNORECASE)
    if m_single:
        day = int(m_single.group(1))
        return day, day
    return None


LEAVE_WORDS = (
    "leave", "absent", "sick", "unavailable", "vacation", "not available", "off work", "away",
)
PRIORITY_WORDS = (("critical", 4), ("urgent", 4), ("vip", 4), ("high", 2), ("medium", 1))


def _parse_clause_deterministic(
    clause: str,
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
) -> dict[str, Any] | None:
    lower = clause.lower().strip()
    if not lower:
        return None

    # 1. Working day cancelled / holiday
    if any(k in lower for k in ("holiday", "shutdown", "cancel working day", "working day cancelled")):
        m_day = re.search(r"\bday\s+(\d+)\b", clause, re.IGNORECASE)
        if m_day:
            return {
                "event_type": EventType.WORKING_DAY_CANCELLED.value,
                "day": int(m_day.group(1)),
                "reason": clause.strip(),
            }

    # 2. Overtime approved
    if "overtime" in lower and ("approve" in lower or "allow" in lower or "add" in lower):
        eng_ids = _match_engineer_ids(clause, engineers_dataset)
        day_range = _extract_day_range(clause)
        m_extra = re.search(r"(\d+(?:\.\d+)?)\s*(?:d|day|days)\b", clause, re.IGNORECASE)
        if eng_ids and day_range:
            return {
                "event_type": EventType.OVERTIME_APPROVED.value,
                "engineer_id": eng_ids[0],
                "start_day": day_range[0],
                "end_day": day_range[1],
                "extra_capacity_days": float(m_extra.group(1)) if m_extra else 0.5,
                "reason": clause.strip(),
            }

    # 3. Engineer leave / unavailable
    if any(k in lower for k in LEAVE_WORDS):
        eng_ids = _match_engineer_ids(clause, engineers_dataset)
        day_range = _extract_day_range(clause)
        if eng_ids and day_range:
            if len(eng_ids) > 1:
                return {
                    "event_type": EventType.MULTIPLE_ENGINEER_LEAVE.value,
                    "engineer_ids": eng_ids,
                    "start_day": day_range[0],
                    "end_day": day_range[1],
                    "reason": clause.strip(),
                }
            return {
                "event_type": EventType.ENGINEER_LEAVE.value,
                "engineer_id": eng_ids[0],
                "start_day": day_range[0],
                "end_day": day_range[1],
                "reason": clause.strip(),
            }

    # 4. Order cancelled
    if "cancel" in lower:
        order_id = _match_order_id(clause, orders_dataset)
        if order_id:
            return {
                "event_type": EventType.ORDER_CANCELLED.value,
                "order_id": order_id,
                "reason": clause.strip(),
            }

    # 5. Rework task added
    if "rework" in lower:
        order_id = _match_order_id(clause, orders_dataset)
        skill = match_skill(clause)
        m_dur = re.search(r"(\d+(?:\.\d+)?)\s*(?:d|day|days)\b", clause, re.IGNORECASE)
        if order_id and skill and m_dur:
            return {
                "event_type": EventType.REWORK_TASK_ADDED.value,
                "order_id": order_id,
                "task_name": skill,
                "duration_days": float(m_dur.group(1)),
                "reason": clause.strip(),
            }

    # 6. Task blocked
    if "block" in lower:
        order_id = _match_order_id(clause, orders_dataset)
        skill = match_skill(clause)
        m_until = re.search(r"\buntil\s+(?:day\s*)?(\d+)\b", clause, re.IGNORECASE)
        if order_id and skill and m_until:
            return {
                "event_type": EventType.TASK_BLOCKED.value,
                "order_id": order_id,
                "task_name": skill,
                "blocked_until_day": int(m_until.group(1)),
                "reason": clause.strip(),
            }

    # 7. Task duration increased / decreased
    if any(k in lower for k in ("increase", "extend", "delay", "decrease", "reduce", "shorten")):
        order_id = _match_order_id(clause, orders_dataset)
        skill = match_skill(clause)
        m_delta = re.search(r"\bby\s+(\d+(?:\.\d+)?)\s*(?:d|day|days)\b", clause, re.IGNORECASE)
        if order_id and skill and m_delta:
            is_dec = any(k in lower for k in ("decrease", "reduce", "shorten"))
            return {
                "event_type": (
                    EventType.TASK_DURATION_DECREASED.value
                    if is_dec
                    else EventType.TASK_DURATION_INCREASED.value
                ),
                "order_id": order_id,
                "task_name": skill,
                "delta_days": float(m_delta.group(1)),
                "reason": clause.strip(),
            }

    # 8. Order due date changed
    if "due" in lower and _match_order_id(clause, orders_dataset):
        order_id = _match_order_id(clause, orders_dataset)
        m_due = re.search(r"\b(?:to\s+)?(?:day\s*)?(\d+)\b\s*$", clause.strip(), re.IGNORECASE)
        if order_id and m_due:
            return {
                "event_type": EventType.ORDER_DUE_DATE_CHANGED.value,
                "order_id": order_id,
                "due_day": int(m_due.group(1)),
                "reason": clause.strip(),
            }

    # 9. Order priority changed
    if "priority" in lower and _match_order_id(clause, orders_dataset):
        order_id = _match_order_id(clause, orders_dataset)
        m_weight = re.search(r"\b(?:to\s+)?(\d+)\b\s*$", clause.strip(), re.IGNORECASE)
        if order_id and m_weight:
            return {
                "event_type": EventType.ORDER_PRIORITY_CHANGED.value,
                "order_id": order_id,
                "priority_weight": int(m_weight.group(1)),
                "reason": clause.strip(),
            }
    named_weight = next(
        (w for word, w in PRIORITY_WORDS if re.search(rf"\b{word}\b", lower)), None
    )
    if named_weight and _match_order_id(clause, orders_dataset):
        return {
            "event_type": EventType.ORDER_PRIORITY_CHANGED.value,
            "order_id": _match_order_id(clause, orders_dataset),
            "priority_weight": named_weight,
            "reason": clause.strip(),
        }

    # 10. New order
    m_new_ord = re.search(r"\b([A-Za-z]+-\d+)\b", clause)
    if m_new_ord and ("new order" in lower or "rush order" in lower or "add order" in lower):
        new_id = m_new_ord.group(1).upper()
        existing_ids = {o.order_id.upper() for o in orders_dataset.orders}
        if new_id not in existing_ids:
            m_tr = re.search(r"(\d+)\s*tr\b", clause, re.IGNORECASE)
            m_due = re.search(r"\bdue\s+(?:day\s*)?(\d+)\b", clause, re.IGNORECASE)
            weight = 4 if "critical" in lower or "vip" in lower else (2 if "high" in lower else 1)
            capacity = int(m_tr.group(1)) if m_tr else 100
            due_day = int(m_due.group(1)) if m_due else 12
            return {
                "event_type": EventType.NEW_ORDER.value,
                "order_id": new_id,
                "chiller_type": f"{capacity} TR Rush Order",
                "capacity_tr": capacity,
                "priority_weight": weight,
                "due_day": due_day,
                "task_durations_days": {skill: 1.0 for skill in CANONICAL_SKILLS},
                "reason": clause.strip(),
            }

    return None


def _parse_with_groq(
    text: str,
    cutoff_day: int,
    scenario_id: str,
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    api_key: str,
    model_name: str,
) -> dict[str, Any]:
    engineers_summary = [
        {"engineer_id": e.engineer_id, "name": e.name}
        for e in engineers_dataset.engineers
    ]
    orders_summary = [
        {"order_id": o.order_id, "capacity_tr": o.capacity_tr, "due_day": o.due_day}
        for o in orders_dataset.orders
    ]
    event_types_list = sorted(e.value for e in ALL_EVENT_TYPES)

    system_prompt = (
        "You convert plain-English chiller engineering disruption requests into strict JSON.\n"
        "Return ONLY a JSON object with keys: scenario_id, cutoff_day, description, events.\n"
        f"Allowed event_type values: {event_types_list}\n"
        f"Allowed canonical skill names: {list(CANONICAL_SKILLS)}\n"
        f"Known engineers: {json.dumps(engineers_summary)}\n"
        f"Known orders: {json.dumps(orders_summary)}\n"
        f"Default scenario_id: {scenario_id}\n"
        f"Default cutoff_day: {cutoff_day}\n"
        "All task durations must be positive multiples of 0.5 days. "
        "Do NOT invent unknown event types or engineer IDs."
    )

    body = {
        "model": model_name,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": text},
        ],
    }
    headers = {"Authorization": f"Bearer {api_key}"}
    with httpx.Client(timeout=20.0) as client:
        response = client.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers=headers,
            json=body,
        )
        response.raise_for_status()
        data = response.json()

    raw_json_text = data["choices"][0]["message"]["content"]
    parsed = json.loads(raw_json_text)
    if not isinstance(parsed, dict):
        raise EventValidationError("LLM returned non-object JSON payload.")
    return parsed


def _parse_with_gemini(
    text: str,
    cutoff_day: int,
    scenario_id: str,
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    api_key: str,
    model_name: str,
) -> dict[str, Any]:
    engineers_summary = [
        {"engineer_id": e.engineer_id, "name": e.name}
        for e in engineers_dataset.engineers
    ]
    orders_summary = [
        {"order_id": o.order_id, "capacity_tr": o.capacity_tr, "due_day": o.due_day}
        for o in orders_dataset.orders
    ]
    event_types_list = sorted(e.value for e in ALL_EVENT_TYPES)

    system_prompt = (
        "You convert plain-English chiller engineering disruption requests into strict JSON.\n"
        "Return ONLY a JSON object with keys: scenario_id, cutoff_day, description, events.\n"
        f"Allowed event_type values: {event_types_list}\n"
        f"Allowed canonical skill names: {list(CANONICAL_SKILLS)}\n"
        f"Known engineers: {json.dumps(engineers_summary)}\n"
        f"Known orders: {json.dumps(orders_summary)}\n"
        f"Default scenario_id: {scenario_id}\n"
        f"Default cutoff_day: {cutoff_day}\n"
        "All task durations must be positive multiples of 0.5 days. "
        "Do NOT invent unknown event types or engineer IDs."
    )

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model_name}:generateContent?key={api_key}"
    )
    body = {
        "contents": [
            {"role": "user", "parts": [{"text": f"{system_prompt}\n\nRequest:\n{text}"}]}
        ],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
        },
    }

    with httpx.Client(timeout=20.0) as client:
        response = client.post(url, json=body)
        response.raise_for_status()
        data = response.json()

    raw_json_text = data["candidates"][0]["content"]["parts"][0]["text"]
    parsed = json.loads(raw_json_text)
    if not isinstance(parsed, dict):
        raise EventValidationError("LLM returned non-object JSON payload.")
    return parsed


def parse_disruption_text(
    text: str,
    orders_dataset: OrdersDataset,
    engineers_dataset: EngineersDataset,
    *,
    cutoff_day: int = 3,
    scenario_id: str = "nl_disruption",
    api_key: str | None = None,
    groq_api_key: str | None = None,
    model_name: str | None = None,
) -> ParsedEventResult:
    """Parse plain-English disruption text into a strictly validated event batch JSON.

    Provider priority: Groq (``GROQ_API_KEY``) -> Gemini (``GEMINI_API_KEY``) -> deterministic.
    Always runs ``EventValidator`` before returning (fails closed on invalid output).
    """
    cleaned = text.strip()
    if not cleaned:
        raise EventValidationError("Disruption text cannot be empty.")

    effective_groq_key = (
        groq_api_key if groq_api_key is not None else os.getenv("GROQ_API_KEY", "").strip()
    )
    effective_gemini_key = (
        api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "").strip()
    )
    effective_groq_model = model_name or os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL)
    effective_gemini_model = model_name or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    warnings: list[str] = []

    raw_batch: dict[str, Any] | None = None
    parser_mode = "deterministic"

    if effective_groq_key:
        try:
            raw_batch = _parse_with_groq(
                cleaned,
                cutoff_day,
                scenario_id,
                orders_dataset,
                engineers_dataset,
                effective_groq_key,
                effective_groq_model,
            )
            parser_mode = "groq"
        except Exception:
            warnings.append(
                "Groq API unavailable or rejected request; trying fallback parser."
            )
            raw_batch = None

    if raw_batch is None and effective_gemini_key:
        try:
            raw_batch = _parse_with_gemini(
                cleaned,
                cutoff_day,
                scenario_id,
                orders_dataset,
                engineers_dataset,
                effective_gemini_key,
                effective_gemini_model,
            )
            parser_mode = "gemini"
        except Exception:
            warnings.append(
                "Gemini API unavailable or rejected request; fell back to deterministic parser."
            )
            raw_batch = None

    if raw_batch is None:
        parser_mode = "deterministic"
        if not effective_groq_key and not effective_gemini_key:
            warnings.append(
                "No LLM API key configured (GROQ_API_KEY/GEMINI_API_KEY); "
                "parsed using deterministic rule-based parser. "
                "Review the generated JSON before running CP-SAT."
            )
        # "Today" is the morning of the replan day.
        dated = re.sub(r"\btoday\b", f"Day {cutoff_day}", cleaned, flags=re.IGNORECASE)
        dated = re.sub(r"\btomorrow\b", f"Day {cutoff_day + 1}", dated, flags=re.IGNORECASE)
        clauses = re.split(r"(?:\band\b|;|,|\n|(?<!\d)\.(?!\d))", dated, flags=re.IGNORECASE)
        # Re-join simple multi-engineer leave phrases like "E1 and E5 on leave Days 4-5".
        if len(clauses) >= 2 and re.fullmatch(r"\s*(?:E\d+|[A-Za-z]+)\s*", clauses[0]):
            merged = f"{clauses[0]} and {clauses[1]}"
            clauses = [merged, *clauses[2:]]

        events: list[dict[str, Any]] = []
        for clause in clauses:
            event = _parse_clause_deterministic(clause, orders_dataset, engineers_dataset)
            if event is not None:
                events.append(event)

        for event in events:
            if event["event_type"] == EventType.NEW_ORDER.value:
                warnings.append(
                    f"No task times were given for {event['order_id']}, so 1 day per step is "
                    "assumed. Use the form to enter the real times."
                )

        if not events:
            raise EventValidationError(
                "Could not parse any supported disruption events from the input text. "
                "Try phrasing like: 'Anil is on leave Days 3-5 and cancel ORD-104'."
            )

        raw_batch = {
            "scenario_id": scenario_id,
            "cutoff_day": cutoff_day,
            "description": cleaned,
            "events": events,
        }

    # Mandatory fail-closed validation regardless of parser mode (LLM or deterministic).
    validator = EventValidator(
        existing_order_ids={o.order_id for o in orders_dataset.orders},
        valid_engineer_ids={e.engineer_id for e in engineers_dataset.engineers},
        supported_event_types=ALL_EVENT_TYPES,
    )
    validated_batch = validator.validate_batch_dict(raw_batch, source_name=f"nlp_{parser_mode}")

    normalized = {
        "scenario_id": validated_batch.scenario_id,
        "cutoff_day": validated_batch.cutoff_day,
        "description": validated_batch.description,
        "events": [
            {
                "event_id": ev.event_id,
                "event_type": ev.event_type.value,
                **({"reason": ev.reason} if ev.reason else {}),
                **({"effective_day": ev.effective_day} if ev.effective_day is not None else {}),
                **ev.payload,
            }
            for ev in validated_batch.events
        ],
    }
    return ParsedEventResult(
        batch_dict=normalized,
        parser_mode=parser_mode,
        warnings=tuple(warnings),
    )
