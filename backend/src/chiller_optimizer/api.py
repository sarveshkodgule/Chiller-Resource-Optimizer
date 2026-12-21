"""FastAPI REST API exposing the Chiller Resource Allocation Optimizer."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from chiller_optimizer import __version__
from chiller_optimizer.assistant import AssistantToolchain, ManagementAssistant
from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.env_loader import load_env_file

load_env_file()
from chiller_optimizer.db import MongoRepository
from chiller_optimizer.disruption_engine import (
    SUPPORTED_EVENT_TYPES,
    EventManager,
    EventType,
    EventValidationError,
    EventValidator,
    ImpactAnalyzer,
    MitigationRecommendationEngine,
    PlanningDataUpdater,
    ScheduleComparator,
    ScheduleReoptimizer,
    parse_disruption_text,
)
from chiller_optimizer.duration import days_to_ticks
from chiller_optimizer.models import (
    CANONICAL_SKILLS,
    CANONICAL_SKILL_SET,
    Engineer,
    EngineersDataset,
    Order,
    OrdersDataset,
    ScheduledTask,
)
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule

BACKEND_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = BACKEND_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"
SCENARIO2_EVENTS_PATH = DATA_DIR / "events_scenario2.json"

DEFAULT_CORS_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
]


class OrderCreateRequest(BaseModel):
    order_id: str = Field(..., min_length=1)
    chiller_type: str = Field(..., min_length=1)
    capacity_tr: int = Field(..., gt=0)
    priority_weight: int = Field(..., gt=0)
    due_day: int = Field(..., gt=0)
    task_durations_days: dict[str, float]


class EngineerCreateRequest(BaseModel):
    engineer_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    primary_skills: list[str]
    secondary_skills: list[str] = Field(default_factory=list)
    max_capacity_tr_by_skill: dict[str, int] = Field(default_factory=dict)
    notes: str = ""


class SolveBaselineRequest(BaseModel):
    horizon_days: int | None = Field(default=None, gt=0)
    time_limit_seconds: float = Field(default=30.0, gt=0)
    random_seed: int = 42


class DisruptionRequest(BaseModel):
    scenario_id: str = Field(..., min_length=1)
    cutoff_day: int = Field(..., gt=0)
    description: str = ""
    events: list[dict[str, Any]]
    run_mitigation_simulations: bool = True
    horizon_days: int | None = Field(default=None, gt=0)
    time_limit_seconds: float = Field(default=30.0, gt=0)
    random_seed: int = 42


class ParseDisruptionTextRequest(BaseModel):
    text: str = Field(..., min_length=1)
    cutoff_day: int = Field(default=3, gt=0)
    scenario_id: str = Field(default="nl_disruption", min_length=1)


class AssistantAskRequest(BaseModel):
    question: str = Field(..., min_length=1)
    cutoff_day: int = Field(default=3, gt=0)
    events: list[dict[str, Any]] | None = None
    run_simulations: bool = True


def _serialize_task(task: ScheduledTask) -> dict[str, Any]:
    return {
        "order_id": task.order_id,
        "task_name": task.task_name,
        "assigned_engineer": task.assigned_engineer,
        "start_day": task.start_day,
        "end_day": task.end_day,
        "duration_days": task.duration_days,
        "is_secondary_skill": task.is_secondary_skill,
    }


def _load_current_datasets(repo: MongoRepository) -> tuple[OrdersDataset, EngineersDataset]:
    base_orders = load_orders(ORDERS_PATH)
    base_engineers = load_engineers(ENGINEERS_PATH)
    repo.seed_if_empty(base_orders, base_engineers)

    db_orders = repo.load_orders()
    db_engineers = repo.load_engineers()

    orders_ds = (
        OrdersDataset(
            scenario=base_orders.scenario,
            start_day=base_orders.start_day,
            orders=tuple(db_orders),
        )
        if db_orders
        else base_orders
    )
    engineers_ds = (
        EngineersDataset(
            secondary_skill_multiplier=base_engineers.secondary_skill_multiplier,
            engineers=tuple(db_engineers),
        )
        if db_engineers
        else base_engineers
    )
    return orders_ds, engineers_ds


def create_app(repository: MongoRepository | None = None) -> FastAPI:
    app = FastAPI(
        title="Chiller Resource Optimizer API",
        version=__version__,
        description=(
            "REST API wrapping the Google OR-Tools CP-SAT chiller design engineering "
            "scheduler and generalized event-driven disruption engine."
        ),
    )

    cors_env = os.getenv("CORS_ORIGINS")
    allow_origins = (
        [origin.strip() for origin in cors_env.split(",") if origin.strip()]
        if cors_env
        else DEFAULT_CORS_ORIGINS
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    repo = repository or MongoRepository()

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "mongodb": "connected" if repo.ping() else "disconnected",
            "mongodb_db": repo.db_name,
            "supported_event_count": len(SUPPORTED_EVENT_TYPES),
        }

    @app.get("/api/skills")
    def get_skills() -> dict[str, Any]:
        return {"skills": list(CANONICAL_SKILLS)}

    @app.get("/api/event-types")
    def get_event_types() -> dict[str, Any]:
        return {"event_types": [e.value for e in EventType]}

    @app.get("/api/presets/scenario2-events")
    def get_scenario2_preset() -> dict[str, Any]:
        return json.loads(SCENARIO2_EVENTS_PATH.read_text(encoding="utf-8"))

    @app.get("/api/orders")
    def list_orders() -> dict[str, Any]:
        orders_ds, _ = _load_current_datasets(repo)
        return {
            "scenario": orders_ds.scenario,
            "start_day": orders_ds.start_day,
            "orders": [asdict(order) for order in orders_ds.orders],
        }

    @app.post("/api/orders", status_code=201)
    def create_order(req: OrderCreateRequest) -> dict[str, Any]:
        orders_ds, _ = _load_current_datasets(repo)
        if any(o.order_id == req.order_id.strip() for o in orders_ds.orders):
            raise HTTPException(
                status_code=409,
                detail=f"Order '{req.order_id}' already exists.",
            )

        for skill in req.task_durations_days:
            if skill not in CANONICAL_SKILL_SET:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unknown skill '{skill}'. Valid skills: {list(CANONICAL_SKILLS)}.",
                )
        missing = [s for s in CANONICAL_SKILLS if s not in req.task_durations_days]
        if missing:
            raise HTTPException(
                status_code=400,
                detail=f"Missing required task durations for: {missing}.",
            )
        normalized_durations: dict[str, float] = {}
        for skill in CANONICAL_SKILLS:
            val = float(req.task_durations_days[skill])
            try:
                days_to_ticks(val)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            normalized_durations[skill] = val

        order = Order(
            order_id=req.order_id.strip(),
            chiller_type=req.chiller_type.strip(),
            capacity_tr=req.capacity_tr,
            priority_weight=req.priority_weight,
            due_day=req.due_day,
            task_durations_days=normalized_durations,
        )
        persisted = repo.upsert_order(order)
        if not persisted:
            raise HTTPException(
                status_code=503,
                detail="MongoDB is not connected; start MongoDB to persist new orders.",
            )
        return {"order": asdict(order), "persisted": True}

    @app.get("/api/engineers")
    def list_engineers() -> dict[str, Any]:
        _, engineers_ds = _load_current_datasets(repo)
        return {
            "secondary_skill_multiplier": engineers_ds.secondary_skill_multiplier,
            "engineers": [
                {
                    **asdict(eng),
                    "primary_skills": list(eng.primary_skills),
                    "secondary_skills": list(eng.secondary_skills),
                }
                for eng in engineers_ds.engineers
            ],
        }

    @app.post("/api/engineers", status_code=201)
    def create_engineer(req: EngineerCreateRequest) -> dict[str, Any]:
        _, engineers_ds = _load_current_datasets(repo)
        if any(e.engineer_id == req.engineer_id.strip() for e in engineers_ds.engineers):
            raise HTTPException(
                status_code=409,
                detail=f"Engineer '{req.engineer_id}' already exists.",
            )
        if not req.primary_skills and not req.secondary_skills:
            raise HTTPException(
                status_code=400,
                detail="Engineer must have at least one primary or secondary skill.",
            )
        for skill in req.primary_skills + req.secondary_skills:
            if skill not in CANONICAL_SKILL_SET:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unknown skill '{skill}'. Valid skills: {list(CANONICAL_SKILLS)}.",
                )
        overlap = set(req.primary_skills) & set(req.secondary_skills)
        if overlap:
            raise HTTPException(
                status_code=400,
                detail=f"Skills cannot be both primary and secondary: {sorted(overlap)}.",
            )
        engineer = Engineer(
            engineer_id=req.engineer_id.strip(),
            name=req.name.strip(),
            primary_skills=tuple(req.primary_skills),
            secondary_skills=tuple(req.secondary_skills),
            max_capacity_tr_by_skill=dict(req.max_capacity_tr_by_skill),
            notes=req.notes,
        )
        persisted = repo.upsert_engineer(engineer)
        if not persisted:
            raise HTTPException(
                status_code=503,
                detail="MongoDB is not connected; start MongoDB to persist new engineers.",
            )
        return {
            "engineer": {
                **asdict(engineer),
                "primary_skills": list(engineer.primary_skills),
                "secondary_skills": list(engineer.secondary_skills),
            },
            "persisted": True,
        }

    @app.post("/api/solve/baseline")
    def solve_baseline(req: SolveBaselineRequest) -> dict[str, Any]:
        orders_ds, engineers_ds = _load_current_datasets(repo)
        config = SolverConfig(
            horizon_days=req.horizon_days,
            time_limit_seconds=req.time_limit_seconds,
            random_seed=req.random_seed,
        )
        result = solve_baseline_schedule(orders_ds, engineers_ds, config)

        response: dict[str, Any] = {
            "scenario_id": orders_ds.scenario,
            "run_type": "baseline",
            "status": result.status.value,
            "has_solution": result.has_solution,
            "horizon_days": result.horizon_days,
            "wall_time_seconds": round(result.wall_time_seconds, 4),
            "objective_weighted_tardiness_days": result.objective_weighted_tardiness_days,
            "secondary_skill_multiplier": engineers_ds.secondary_skill_multiplier,
            "message": result.message,
            "tasks": [_serialize_task(t) for t in result.tasks],
            "order_summaries": [asdict(s) for s in result.order_summaries],
            "engineers": [
                {"engineer_id": e.engineer_id, "name": e.name}
                for e in engineers_ds.engineers
            ],
            "orders": [
                {"order_id": o.order_id, "due_day": o.due_day, "chiller_type": o.chiller_type}
                for o in orders_ds.orders
            ],
        }
        response["persisted"] = repo.save_run(
            {
                "scenario_id": orders_ds.scenario,
                "run_type": "baseline",
                "status": result.status.value,
                "weighted_tardiness_days": result.objective_weighted_tardiness_days,
                "task_count": len(result.tasks),
                "horizon_days": result.horizon_days,
            }
        )
        return response

    @app.post("/api/disrupt/parse-text")
    def parse_text_to_events(req: ParseDisruptionTextRequest) -> dict[str, Any]:
        orders_ds, engineers_ds = _load_current_datasets(repo)
        try:
            parsed = parse_disruption_text(
                req.text,
                orders_ds,
                engineers_ds,
                cutoff_day=req.cutoff_day,
                scenario_id=req.scenario_id,
            )
        except EventValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail="Natural-language parser error.",
            ) from exc
        return {
            "batch": parsed.batch_dict,
            "parser_mode": parsed.parser_mode,
            "warnings": list(parsed.warnings),
        }

    @app.post("/api/disrupt")
    def run_disruption(req: DisruptionRequest) -> dict[str, Any]:
        orders_ds, engineers_ds = _load_current_datasets(repo)
        raw_batch = {
            "scenario_id": req.scenario_id,
            "cutoff_day": req.cutoff_day,
            "description": req.description,
            "events": req.events,
        }
        try:
            batch = EventValidator(
                existing_order_ids={o.order_id for o in orders_ds.orders},
                valid_engineer_ids={e.engineer_id for e in engineers_ds.engineers},
                supported_event_types=SUPPORTED_EVENT_TYPES,
            ).validate_batch_dict(raw_batch, source_name="api_request")
        except EventValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        config = SolverConfig(
            horizon_days=req.horizon_days,
            time_limit_seconds=req.time_limit_seconds,
            random_seed=req.random_seed,
        )
        baseline = solve_baseline_schedule(orders_ds, engineers_ds, config)
        if not baseline.has_solution:
            return {
                "scenario_id": batch.scenario_id,
                "run_type": "disruption",
                "status": baseline.status.value,
                "has_solution": False,
                "message": f"Baseline infeasible: {baseline.message}",
                "tasks": [],
            }

        event_manager = EventManager()
        try:
            state = PlanningDataUpdater().apply_batch(
                orders_ds,
                engineers_ds,
                batch,
                event_manager=event_manager,
            )
        except EventValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        reopt = ScheduleReoptimizer().reoptimize(
            baseline,
            state,
            config,
            event_manager=event_manager,
        )
        impact = ImpactAnalyzer().analyze(baseline, state, reopt.freeze_partition)
        comparison = ScheduleComparator().compare(baseline, reopt)
        recommendations = MitigationRecommendationEngine().evaluate(
            baseline,
            reopt,
            comparison,
            config,
            run_simulations=req.run_mitigation_simulations,
        )
        audit_dicts = [asdict(entry) for entry in event_manager.history]
        persisted_audit = repo.save_audit_entries(batch.scenario_id, audit_dicts)
        persisted_run = repo.save_run(
            {
                "scenario_id": batch.scenario_id,
                "run_type": "disruption",
                "status": reopt.result.status.value,
                "weighted_tardiness_days": reopt.result.objective_weighted_tardiness_days,
                "task_count": len(reopt.result.tasks),
                "horizon_days": reopt.result.horizon_days,
                "event_count": len(batch.events),
            }
        )

        return {
            "scenario_id": batch.scenario_id,
            "run_type": "disruption",
            "cutoff_day": batch.cutoff_day,
            "status": reopt.result.status.value,
            "has_solution": reopt.result.has_solution,
            "horizon_days": reopt.result.horizon_days,
            "wall_time_seconds": round(reopt.result.wall_time_seconds, 4),
            "objective_weighted_tardiness_days": reopt.result.objective_weighted_tardiness_days,
            "baseline_weighted_tardiness_days": baseline.objective_weighted_tardiness_days,
            "secondary_skill_multiplier": state.engineers_dataset.secondary_skill_multiplier,
            "tasks": [_serialize_task(t) for t in reopt.result.tasks],
            "leave_windows": [asdict(lw) for lw in state.leave_windows],
            "engineers": [
                {"engineer_id": e.engineer_id, "name": e.name}
                for e in state.engineers_dataset.engineers
            ],
            "orders": [
                {"order_id": o.order_id, "due_day": o.due_day, "chiller_type": o.chiller_type}
                for o in state.orders_dataset.orders
            ],
            "impact": asdict(impact),
            "comparison": asdict(comparison),
            "recommendations": [asdict(rec) for rec in recommendations],
            "audit_log": audit_dicts,
            "persisted": persisted_run and persisted_audit,
        }

    @app.post("/api/assistant/ask")
    def ask_management_assistant(req: AssistantAskRequest) -> dict[str, Any]:
        orders_ds, engineers_ds = _load_current_datasets(repo)
        toolchain = AssistantToolchain(
            orders_ds,
            engineers_ds,
            cutoff_day=req.cutoff_day,
            events=req.events,
            run_simulations=req.run_simulations,
        )
        try:
            response = ManagementAssistant().ask(
                req.question,
                orders_ds,
                toolchain,
            )
        except EventValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return asdict(response)

    @app.get("/api/runs")
    def list_runs(limit: int = 25) -> dict[str, Any]:
        return {"runs": repo.list_runs(limit=limit), "mongodb": "connected" if repo.ping() else "disconnected"}

    @app.get("/api/audit-logs")
    def list_audit_logs(limit: int = 100) -> dict[str, Any]:
        return {"audit_logs": repo.list_audit_logs(limit=limit), "mongodb": "connected" if repo.ping() else "disconnected"}

    return app


app = create_app()
