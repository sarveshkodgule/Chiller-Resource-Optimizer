"""FastAPI REST API exposing the Chiller Resource Allocation Optimizer."""

from __future__ import annotations

import csv
import io
import json
import os
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from chiller_optimizer import __version__
from chiller_optimizer.assistant import AssistantToolchain, ManagementAssistant
from chiller_optimizer.bottleneck import (
    compute_utilization,
    find_single_point_tasks,
    primary_bottlenecks,
    rank_bottlenecks,
)
from chiller_optimizer.data_loader import load_engineers, load_orders
from chiller_optimizer.env_loader import load_env_file

load_env_file()
from chiller_optimizer.db import InMemoryRepository, MongoRepository, create_repository
from chiller_optimizer.disruption import interrupted_segments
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
    TICKS_PER_DAY,
    Engineer,
    EngineersDataset,
    Order,
    OrdersDataset,
    ScheduledTask,
    ScheduleResult,
)
from chiller_optimizer.scheduler import SolverConfig, solve_baseline_schedule, what_if_config

BACKEND_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = BACKEND_ROOT / "data"
ORDERS_PATH = DATA_DIR / "orders.json"
ENGINEERS_PATH = DATA_DIR / "engineers.json"
SCENARIO2_EVENTS_PATH = DATA_DIR / "events_scenario2.json"

# Sample datasets that can be loaded from the web UI: name -> (label, orders, engineers).
SAMPLES: dict[str, tuple[str, Path, Path]] = {
    "assignment": ("Assignment data (4 orders)", ORDERS_PATH, ENGINEERS_PATH),
    "larger": (
        "Larger example (8 orders)",
        DATA_DIR / "sample_larger_orders.json",
        DATA_DIR / "sample_larger_engineers.json",
    ),
}

WEB_TIME_LIMIT_SECONDS = 10.0

Repository = MongoRepository | InMemoryRepository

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
    time_limit_seconds: float = Field(default=WEB_TIME_LIMIT_SECONDS, gt=0)
    random_seed: int = 42


class DisruptionRequest(BaseModel):
    scenario_id: str = Field(..., min_length=1)
    cutoff_day: int = Field(..., gt=0)
    description: str = ""
    events: list[dict[str, Any]]
    run_mitigation_simulations: bool = True
    resume_interrupted: bool = False
    horizon_days: int | None = Field(default=None, gt=0)
    time_limit_seconds: float = Field(default=WEB_TIME_LIMIT_SECONDS, gt=0)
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


class ApproveScheduleRequest(BaseModel):
    scenario_id: str = Field(..., min_length=1)
    run_type: str = Field(default="baseline")
    status: str = Field(..., min_length=1)
    horizon_days: int
    objective_weighted_tardiness_days: float | None = None
    secondary_skill_multiplier: float | None = None
    tasks: list[dict[str, Any]]
    order_summaries: list[dict[str, Any]] = Field(default_factory=list)
    engineers: list[dict[str, Any]] = Field(default_factory=list)
    orders: list[dict[str, Any]] = Field(default_factory=list)
    leave_windows: list[dict[str, Any]] = Field(default_factory=list)
    interrupted_segments: list[dict[str, Any]] = Field(default_factory=list)
    cutoff_day: int | None = None
    approved_by: str = Field(default="Manager", min_length=1)
    approval_note: str = ""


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


def _compute_utilization_and_bottlenecks(
    result: ScheduleResult,
    orders_ds: OrdersDataset,
    engineers_ds: EngineersDataset,
    config: SolverConfig,
) -> dict[str, Any]:
    """Compute utilization (%), what-if bottleneck ranking, and single points of failure."""
    fast_config = what_if_config(config)
    # Improvements are only comparable when the current plan is a proven optimum,
    # and there is nothing to improve when no order is late.
    ranking = (
        rank_bottlenecks(
            engineers_ds,
            float(result.objective_weighted_tardiness_days or 0.0),
            lambda team: solve_baseline_schedule(orders_ds, team, fast_config),
        )
        if result.status.value == "OPTIMAL" and result.objective_weighted_tardiness_days
        else ()
    )
    return {
        "measurement_window_days": max((t.end_day for t in result.tasks), default=0.0),
        "engineer_utilization": [
            asdict(r) for r in compute_utilization(result.tasks, engineers_ds)
        ],
        "bottleneck_ranking": [asdict(r) for r in ranking],
        "primary_bottleneck": [asdict(r) for r in primary_bottlenecks(ranking)],
        "single_point_of_failure_tasks": [
            asdict(p) for p in find_single_point_tasks(orders_ds, engineers_ds)
        ],
    }


def _compute_schedule_diff(
    active: dict[str, Any] | None,
    draft_tasks: list[dict[str, Any]],
    draft_order_summaries: list[dict[str, Any]],
    draft_weighted_tardiness: float | None,
) -> dict[str, Any]:
    """Compare a proposed draft schedule against the currently approved active schedule."""
    if not active:
        return {
            "has_active": False,
            "weighted_tardiness_delta": None,
            "changed_task_count": len(draft_tasks),
            "order_diffs": [],
        }

    active_wt = active.get("objective_weighted_tardiness_days")
    wt_delta = (
        round(draft_weighted_tardiness - active_wt, 2)
        if draft_weighted_tardiness is not None and active_wt is not None
        else None
    )

    active_task_map = {
        (t["order_id"], t["task_name"]): t for t in active.get("tasks", [])
    }
    draft_task_map = {(t["order_id"], t["task_name"]): t for t in draft_tasks}
    changed_tasks = 0
    for key in set(active_task_map) | set(draft_task_map):
        a_t = active_task_map.get(key)
        d_t = draft_task_map.get(key)
        if (
            a_t is None
            or d_t is None
            or a_t.get("assigned_engineer") != d_t.get("assigned_engineer")
            or a_t.get("start_day") != d_t.get("start_day")
            or a_t.get("end_day") != d_t.get("end_day")
        ):
            changed_tasks += 1

    active_orders = {
        o["order_id"]: o for o in active.get("order_summaries", [])
    }
    order_diffs: list[dict[str, Any]] = []
    for d_o in draft_order_summaries:
        oid = d_o["order_id"]
        a_o = active_orders.get(oid)
        if a_o is None:
            status = "NEW_ORDER"
            delta = None
        else:
            delta = round(float(d_o["completion_day"]) - float(a_o["completion_day"]), 2)
            status = "SLIPPED" if delta > 0 else ("IMPROVED" if delta < 0 else "UNCHANGED")
        order_diffs.append(
            {
                "order_id": oid,
                "active_completion_day": a_o["completion_day"] if a_o else None,
                "draft_completion_day": d_o["completion_day"],
                "delta_days": delta,
                "status": status,
            }
        )

    return {
        "has_active": True,
        "active_version": active.get("version"),
        "active_weighted_tardiness_days": active_wt,
        "draft_weighted_tardiness_days": draft_weighted_tardiness,
        "weighted_tardiness_delta": wt_delta,
        "changed_task_count": changed_tasks,
        "order_diffs": order_diffs,
    }


def _load_current_datasets(repo: Repository) -> tuple[OrdersDataset, EngineersDataset]:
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


def _build_order(req: OrderCreateRequest) -> Order:
    unknown = [s for s in req.task_durations_days if s not in CANONICAL_SKILL_SET]
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown skill '{unknown[0]}'. Valid skills: {list(CANONICAL_SKILLS)}.",
        )
    missing = [s for s in CANONICAL_SKILLS if s not in req.task_durations_days]
    if missing:
        raise HTTPException(
            status_code=400, detail=f"Missing required task durations for: {missing}."
        )
    durations: dict[str, float] = {}
    for skill in CANONICAL_SKILLS:
        days = float(req.task_durations_days[skill])
        try:
            days_to_ticks(days)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if days <= 0:
            raise HTTPException(status_code=400, detail=f"'{skill}' must be longer than 0 days.")
        durations[skill] = days
    return Order(
        order_id=req.order_id.strip(),
        chiller_type=req.chiller_type.strip(),
        capacity_tr=req.capacity_tr,
        priority_weight=req.priority_weight,
        due_day=req.due_day,
        task_durations_days=durations,
    )


def _build_engineer(req: EngineerCreateRequest) -> Engineer:
    if not req.primary_skills and not req.secondary_skills:
        raise HTTPException(
            status_code=400,
            detail="Engineer must have at least one primary or secondary skill.",
        )
    for skill in [*req.primary_skills, *req.secondary_skills, *req.max_capacity_tr_by_skill]:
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
    if any(limit <= 0 for limit in req.max_capacity_tr_by_skill.values()):
        raise HTTPException(status_code=400, detail="TR limits must be greater than 0.")
    return Engineer(
        engineer_id=req.engineer_id.strip(),
        name=req.name.strip(),
        primary_skills=tuple(req.primary_skills),
        secondary_skills=tuple(req.secondary_skills),
        max_capacity_tr_by_skill=dict(req.max_capacity_tr_by_skill),
        notes=req.notes,
    )


def create_app(repository: Repository | None = None) -> FastAPI:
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

    repo = repository or create_repository()

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "mongodb": repo.storage_label,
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

        order = _build_order(req)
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
        engineer = _build_engineer(req)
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

    def require_existing(item_id: str, ids: set[str], kind: str) -> None:
        if item_id not in ids:
            raise HTTPException(status_code=404, detail=f"{kind} '{item_id}' does not exist.")

    def require_saved(saved: bool) -> None:
        if not saved:
            raise HTTPException(status_code=503, detail="MongoDB is not connected.")

    @app.put("/api/orders/{order_id}")
    def update_order(order_id: str, req: OrderCreateRequest) -> dict[str, Any]:
        orders_ds, _ = _load_current_datasets(repo)
        require_existing(order_id, {o.order_id for o in orders_ds.orders}, "Order")
        order = _build_order(req.model_copy(update={"order_id": order_id}))
        require_saved(repo.upsert_order(order))
        return {"order": asdict(order), "persisted": True}

    @app.delete("/api/orders/{order_id}")
    def delete_order(order_id: str) -> dict[str, Any]:
        orders_ds, _ = _load_current_datasets(repo)
        ids = {o.order_id for o in orders_ds.orders}
        require_existing(order_id, ids, "Order")
        if len(ids) == 1:
            raise HTTPException(status_code=409, detail="At least one order is needed.")
        require_saved(repo.delete_order(order_id))
        return {"deleted": order_id}

    @app.put("/api/engineers/{engineer_id}")
    def update_engineer(engineer_id: str, req: EngineerCreateRequest) -> dict[str, Any]:
        _, engineers_ds = _load_current_datasets(repo)
        require_existing(engineer_id, {e.engineer_id for e in engineers_ds.engineers}, "Engineer")
        engineer = _build_engineer(req.model_copy(update={"engineer_id": engineer_id}))
        require_saved(repo.upsert_engineer(engineer))
        return {"engineer": asdict(engineer), "persisted": True}

    @app.delete("/api/engineers/{engineer_id}")
    def delete_engineer(engineer_id: str) -> dict[str, Any]:
        _, engineers_ds = _load_current_datasets(repo)
        ids = {e.engineer_id for e in engineers_ds.engineers}
        require_existing(engineer_id, ids, "Engineer")
        if len(ids) == 1:
            raise HTTPException(status_code=409, detail="At least one engineer is needed.")
        require_saved(repo.delete_engineer(engineer_id))
        return {"deleted": engineer_id}

    @app.get("/api/samples")
    def list_samples() -> dict[str, Any]:
        return {"samples": [{"name": n, "label": s[0]} for n, s in SAMPLES.items()]}

    @app.post("/api/samples/{name}/load")
    def load_sample(name: str) -> dict[str, Any]:
        """Replace all current orders and engineers with a sample dataset."""
        if name not in SAMPLES:
            raise HTTPException(status_code=404, detail=f"Unknown sample '{name}'.")
        _, orders_path, engineers_path = SAMPLES[name]
        orders = load_orders(orders_path).orders
        engineers = load_engineers(engineers_path).engineers
        _load_current_datasets(repo)
        require_saved(repo.replace_data(orders, engineers))
        return {"loaded": name, "orders": len(orders), "engineers": len(engineers)}

    @app.get("/api/schedule/active")
    def get_active_schedule() -> dict[str, Any]:
        active = repo.get_active_schedule()
        return {"active": active, "mongodb": repo.storage_label}

    @app.get("/api/schedule/auto-preview")
    def get_auto_preview_schedule() -> dict[str, Any]:
        orders_ds, engineers_ds = _load_current_datasets(repo)
        config = SolverConfig(time_limit_seconds=WEB_TIME_LIMIT_SECONDS)
        result = solve_baseline_schedule(orders_ds, engineers_ds, config)
        tasks = [_serialize_task(t) for t in result.tasks]
        order_summaries = [asdict(s) for s in result.order_summaries]
        active = repo.get_active_schedule()
        analytics = (
            _compute_utilization_and_bottlenecks(result, orders_ds, engineers_ds, config)
            if result.has_solution
            else None
        )
        diff = _compute_schedule_diff(
            active,
            tasks,
            order_summaries,
            result.objective_weighted_tardiness_days,
        )
        return {
            "scenario_id": orders_ds.scenario,
            "run_type": "baseline",
            "schedule_state": "DRAFT_PREVIEW",
            "status": result.status.value,
            "has_solution": result.has_solution,
            "horizon_days": result.horizon_days,
            "wall_time_seconds": round(result.wall_time_seconds, 4),
            "objective_weighted_tardiness_days": result.objective_weighted_tardiness_days,
            "secondary_skill_multiplier": engineers_ds.secondary_skill_multiplier,
            "message": result.message,
            "tasks": tasks,
            "order_summaries": order_summaries,
            "engineers": [
                {"engineer_id": e.engineer_id, "name": e.name}
                for e in engineers_ds.engineers
            ],
            "orders": [
                {"order_id": o.order_id, "due_day": o.due_day, "chiller_type": o.chiller_type}
                for o in orders_ds.orders
            ],
            "analytics": analytics,
            "diff_vs_active": diff,
            "active_version": active.get("version") if active else None,
        }

    @app.post("/api/schedule/approve")
    def approve_schedule(req: ApproveScheduleRequest) -> dict[str, Any]:
        if not req.tasks:
            raise HTTPException(status_code=400, detail="Cannot approve an empty schedule.")
        saved = repo.save_active_schedule(
            {
                "scenario_id": req.scenario_id,
                "run_type": req.run_type,
                "status": req.status,
                "horizon_days": req.horizon_days,
                "objective_weighted_tardiness_days": req.objective_weighted_tardiness_days,
                "secondary_skill_multiplier": req.secondary_skill_multiplier,
                "tasks": req.tasks,
                "order_summaries": req.order_summaries,
                "engineers": req.engineers,
                "orders": req.orders,
                "leave_windows": req.leave_windows,
                "interrupted_segments": req.interrupted_segments,
                "cutoff_day": req.cutoff_day,
                "approved_by": req.approved_by.strip(),
                "approval_note": req.approval_note.strip(),
            }
        )
        if saved is None:
            raise HTTPException(
                status_code=503,
                detail="MongoDB is not connected; start MongoDB to approve and lock schedules.",
            )
        repo.save_run(
            {
                "scenario_id": req.scenario_id,
                "run_type": f"approved_{req.run_type}",
                "status": req.status,
                "weighted_tardiness_days": req.objective_weighted_tardiness_days,
                "task_count": len(req.tasks),
                "horizon_days": req.horizon_days,
                "approved_by": req.approved_by.strip(),
                "version": saved["version"],
            }
        )
        repo.save_audit_entries(
            req.scenario_id,
            [
                {
                    "sequence": 1,
                    "event_id": f"APPROVE-V{saved['version']}",
                    "event_type": "SCHEDULE_APPROVED",
                    "status": "APPLIED",
                    "message": (
                        f"Schedule v{saved['version']} ({req.run_type}) approved by "
                        f"{req.approved_by.strip()}."
                    ),
                }
            ],
        )
        return {"active": saved, "persisted": True}

    @app.get("/api/export/csv")
    def export_schedule_csv() -> StreamingResponse:
        active = repo.get_active_schedule()
        if active and active.get("tasks"):
            tasks = active["tasks"]
            filename = f"{active.get('scenario_id', 'schedule')}_v{active.get('version', 1)}.csv"
        else:
            orders_ds, engineers_ds = _load_current_datasets(repo)
            result = solve_baseline_schedule(orders_ds, engineers_ds, SolverConfig())
            if not result.has_solution:
                raise HTTPException(status_code=409, detail="No feasible schedule available to export.")
            tasks = [_serialize_task(t) for t in result.tasks]
            filename = "scenario1_schedule.csv"

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "Order_ID",
                "Task_Name",
                "Assigned_Engineer",
                "Start_Day",
                "End_Day",
                "Duration_Days",
                "Is_Secondary_Skill",
            ]
        )
        for t in sorted(tasks, key=lambda r: (r["order_id"], float(r["start_day"]))):
            writer.writerow(
                [
                    t["order_id"],
                    t["task_name"],
                    t["assigned_engineer"],
                    t["start_day"],
                    t["end_day"],
                    t["duration_days"],
                    t["is_secondary_skill"],
                ]
            )
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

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

        state = replace(state, resume_interrupted=req.resume_interrupted)
        reopt = ScheduleReoptimizer().reoptimize(
            baseline,
            state,
            config,
            event_manager=event_manager,
        )
        interrupted = interrupted_segments(
            reopt.freeze_partition, (batch.cutoff_day - 1) * TICKS_PER_DAY
        )
        # Report both ways of treating interrupted work, whichever one was selected.
        interrupted_options = None
        if interrupted:
            other = ScheduleReoptimizer().reoptimize(
                baseline,
                replace(state, resume_interrupted=not req.resume_interrupted),
                what_if_config(config),
            )
            selected_obj = reopt.result.objective_weighted_tardiness_days
            other_obj = other.result.objective_weighted_tardiness_days
            interrupted_options = {
                "restart": other_obj if req.resume_interrupted else selected_obj,
                "resume": selected_obj if req.resume_interrupted else other_obj,
            }
        impact = ImpactAnalyzer().analyze(baseline, state, reopt.freeze_partition)
        comparison = ScheduleComparator().compare(baseline, reopt)
        recommendations = MitigationRecommendationEngine().evaluate(
            baseline,
            reopt,
            comparison,
            config,
            run_simulations=req.run_mitigation_simulations,
        )
        ranking = (
            rank_bottlenecks(
                state.engineers_dataset,
                float(reopt.result.objective_weighted_tardiness_days or 0.0),
                lambda team: ScheduleReoptimizer()
                .reoptimize(
                    baseline,
                    replace(state, engineers_dataset=team),
                    what_if_config(config),
                )
                .result,
            )
            if req.run_mitigation_simulations and reopt.result.status.value == "OPTIMAL"
            else ()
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
            "message": reopt.result.message,
            "order_summaries": [asdict(s) for s in reopt.result.order_summaries],
            "bottleneck_ranking": [asdict(r) for r in ranking],
            "engineer_utilization": [
                asdict(r)
                for r in compute_utilization(
                    reopt.result.tasks, state.engineers_dataset, state.leave_windows
                )
            ],
            "resume_interrupted": req.resume_interrupted,
            "interrupted_options": interrupted_options,
            "interrupted_segments": [_serialize_task(t) for t in interrupted],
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
        return {"runs": repo.list_runs(limit=limit), "mongodb": repo.storage_label}

    @app.get("/api/audit-logs")
    def list_audit_logs(limit: int = 100) -> dict[str, Any]:
        return {"audit_logs": repo.list_audit_logs(limit=limit), "mongodb": repo.storage_label}

    return app


app = create_app()
