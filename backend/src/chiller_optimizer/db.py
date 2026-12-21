"""MongoDB persistence repository with graceful fallback when offline.

Configuration via environment variables (no hardcoded credentials or secrets):
- ``MONGODB_URI`` (default: ``mongodb://localhost:27017``)
- ``MONGODB_DB`` (default: ``chiller_optimizer``)
"""

from __future__ import annotations

import logging
import os
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from pymongo import DESCENDING, MongoClient
from pymongo.errors import PyMongoError

from chiller_optimizer.models import Engineer, EngineersDataset, Order, OrdersDataset

logger = logging.getLogger("chiller_optimizer.db")

DEFAULT_MONGODB_URI = "mongodb://localhost:27017"
DEFAULT_MONGODB_DB = "chiller_optimizer"


class MongoRepository:
    """Thin MongoDB repository for orders, engineers, schedule runs, and audit logs."""

    def __init__(
        self,
        uri: str | None = None,
        db_name: str | None = None,
        *,
        server_selection_timeout_ms: int = 1500,
    ) -> None:
        self._uri = uri or os.getenv("MONGODB_URI", DEFAULT_MONGODB_URI)
        self._db_name = db_name or os.getenv("MONGODB_DB", DEFAULT_MONGODB_DB)
        self._timeout_ms = server_selection_timeout_ms
        self._client: MongoClient[dict[str, Any]] | None = None

    @property
    def db_name(self) -> str:
        return self._db_name

    def _get_client(self) -> MongoClient[dict[str, Any]]:
        if self._client is None:
            self._client = MongoClient(
                self._uri,
                serverSelectionTimeoutMS=self._timeout_ms,
            )
        return self._client

    def ping(self) -> bool:
        """Return True if MongoDB responds to ping, False otherwise."""
        try:
            self._get_client().admin.command("ping")
            return True
        except PyMongoError as exc:
            logger.debug("MongoDB ping failed: %s", exc)
            return False

    def _db(self):
        return self._get_client()[self._db_name]

    def seed_if_empty(
        self,
        orders_dataset: OrdersDataset,
        engineers_dataset: EngineersDataset,
    ) -> bool:
        """Seed orders and engineers collections from validated datasets if empty."""
        if not self.ping():
            return False
        db = self._db()
        if db.orders.count_documents({}) == 0:
            db.orders.insert_many([asdict(order) for order in orders_dataset.orders])
        if db.engineers.count_documents({}) == 0:
            db.engineers.insert_many(
                [
                    {
                        **asdict(eng),
                        "primary_skills": list(eng.primary_skills),
                        "secondary_skills": list(eng.secondary_skills),
                    }
                    for eng in engineers_dataset.engineers
                ]
            )
        return True

    def load_orders(self) -> list[Order] | None:
        if not self.ping():
            return None
        docs = list(self._db().orders.find({}, {"_id": 0}))
        if not docs:
            return None
        return [
            Order(
                order_id=str(doc["order_id"]),
                chiller_type=str(doc["chiller_type"]),
                capacity_tr=int(doc["capacity_tr"]),
                priority_weight=int(doc["priority_weight"]),
                due_day=int(doc["due_day"]),
                task_durations_days={str(k): float(v) for k, v in doc["task_durations_days"].items()},
            )
            for doc in docs
        ]

    def upsert_order(self, order: Order) -> bool:
        if not self.ping():
            return False
        self._db().orders.replace_one(
            {"order_id": order.order_id},
            asdict(order),
            upsert=True,
        )
        return True

    def load_engineers(self) -> list[Engineer] | None:
        if not self.ping():
            return None
        docs = list(self._db().engineers.find({}, {"_id": 0}))
        if not docs:
            return None
        return [
            Engineer(
                engineer_id=str(doc["engineer_id"]),
                name=str(doc["name"]),
                primary_skills=tuple(str(s) for s in doc["primary_skills"]),
                secondary_skills=tuple(str(s) for s in doc["secondary_skills"]),
                max_capacity_tr_by_skill={
                    str(k): int(v) for k, v in doc.get("max_capacity_tr_by_skill", {}).items()
                },
                notes=str(doc.get("notes", "")),
            )
            for doc in docs
        ]

    def upsert_engineer(self, engineer: Engineer) -> bool:
        if not self.ping():
            return False
        doc = asdict(engineer)
        doc["primary_skills"] = list(engineer.primary_skills)
        doc["secondary_skills"] = list(engineer.secondary_skills)
        self._db().engineers.replace_one(
            {"engineer_id": engineer.engineer_id},
            doc,
            upsert=True,
        )
        return True

    def save_run(self, payload: dict[str, Any]) -> bool:
        if not self.ping():
            return False
        doc = {
            **payload,
            "created_at": datetime.now(UTC).isoformat(),
        }
        self._db().schedules.insert_one(doc)
        return True

    def list_runs(self, limit: int = 25) -> list[dict[str, Any]]:
        if not self.ping():
            return []
        return list(
            self._db()
            .schedules.find({}, {"_id": 0})
            .sort("created_at", DESCENDING)
            .limit(limit)
        )

    def save_audit_entries(self, scenario_id: str, entries: list[dict[str, Any]]) -> bool:
        if not self.ping() or not entries:
            return False
        now = datetime.now(UTC).isoformat()
        docs = [{**entry, "scenario_id": scenario_id, "logged_at": now} for entry in entries]
        self._db().event_audit_logs.insert_many(docs)
        return True

    def list_audit_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        if not self.ping():
            return []
        return list(
            self._db()
            .event_audit_logs.find({}, {"_id": 0})
            .sort("logged_at", DESCENDING)
            .limit(limit)
        )
