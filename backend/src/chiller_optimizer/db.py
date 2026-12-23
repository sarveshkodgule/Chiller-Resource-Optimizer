"""MongoDB persistence repository with graceful fallback when offline.

Configuration via environment variables (no hardcoded credentials or secrets):
- ``MONGODB_URI`` (default: ``mongodb://localhost:27017``)
- ``MONGODB_DB`` (default: ``chiller_optimizer``)
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Sequence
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
        self._seed_lock = threading.Lock()
        self._seeded = False

    @property
    def storage_label(self) -> str:
        return "connected" if self.ping() else "disconnected"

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

    def _dedupe_collection(self, collection, key_field: str) -> None:
        """Remove any duplicate documents sharing ``key_field`` (keeps first seen)."""
        seen: set[str] = set()
        duplicate_ids: list[Any] = []
        for doc in collection.find({}, {"_id": 1, key_field: 1}):
            key_val = doc.get(key_field)
            if key_val in seen:
                duplicate_ids.append(doc["_id"])
            else:
                seen.add(key_val)
        if duplicate_ids:
            collection.delete_many({"_id": {"$in": duplicate_ids}})
            logger.info(
                "Removed %d duplicate documents from '%s' on '%s'.",
                len(duplicate_ids),
                collection.name,
                key_field,
            )

    def seed_if_empty(
        self,
        orders_dataset: OrdersDataset,
        engineers_dataset: EngineersDataset,
    ) -> bool:
        """Thread-safe idempotent seed with unique indexes on order_id/engineer_id."""
        if self._seeded:
            return True
        if not self.ping():
            return False

        with self._seed_lock:
            if self._seeded:
                return True
            db = self._db()

            # Heal any duplicates created by prior concurrent requests.
            self._dedupe_collection(db.orders, "order_id")
            self._dedupe_collection(db.engineers, "engineer_id")

            db.orders.create_index("order_id", unique=True)
            db.engineers.create_index("engineer_id", unique=True)

            if db.orders.count_documents({}) == 0:
                for order in orders_dataset.orders:
                    db.orders.replace_one(
                        {"order_id": order.order_id},
                        asdict(order),
                        upsert=True,
                    )

            if db.engineers.count_documents({}) == 0:
                for eng in engineers_dataset.engineers:
                    doc = asdict(eng)
                    doc["primary_skills"] = list(eng.primary_skills)
                    doc["secondary_skills"] = list(eng.secondary_skills)
                    db.engineers.replace_one(
                        {"engineer_id": eng.engineer_id},
                        doc,
                        upsert=True,
                    )

            self._seeded = True
        return True

    def load_orders(self) -> list[Order] | None:
        if not self.ping():
            return None
        docs = list(self._db().orders.find({}, {"_id": 0}))
        if not docs:
            return None
        seen: set[str] = set()
        result: list[Order] = []
        for doc in docs:
            order_id = str(doc["order_id"])
            if order_id in seen:
                continue
            seen.add(order_id)
            result.append(
                Order(
                    order_id=order_id,
                    chiller_type=str(doc["chiller_type"]),
                    capacity_tr=int(doc["capacity_tr"]),
                    priority_weight=int(doc["priority_weight"]),
                    due_day=int(doc["due_day"]),
                    task_durations_days={
                        str(k): float(v) for k, v in doc["task_durations_days"].items()
                    },
                )
            )
        return result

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
        seen: set[str] = set()
        result: list[Engineer] = []
        for doc in docs:
            eng_id = str(doc["engineer_id"])
            if eng_id in seen:
                continue
            seen.add(eng_id)
            result.append(
                Engineer(
                    engineer_id=eng_id,
                    name=str(doc["name"]),
                    primary_skills=tuple(str(s) for s in doc["primary_skills"]),
                    secondary_skills=tuple(str(s) for s in doc["secondary_skills"]),
                    max_capacity_tr_by_skill={
                        str(k): int(v) for k, v in doc.get("max_capacity_tr_by_skill", {}).items()
                    },
                    notes=str(doc.get("notes", "")),
                )
            )
        return result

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

    def delete_order(self, order_id: str) -> bool:
        if not self.ping():
            return False
        return self._db().orders.delete_one({"order_id": order_id}).deleted_count > 0

    def delete_engineer(self, engineer_id: str) -> bool:
        if not self.ping():
            return False
        return self._db().engineers.delete_one({"engineer_id": engineer_id}).deleted_count > 0

    def replace_data(self, orders: Sequence[Order], engineers: Sequence[Engineer]) -> bool:
        """Replace all orders and engineers; history and approvals are kept."""
        if not self.ping():
            return False
        self._db().orders.delete_many({})
        self._db().engineers.delete_many({})
        for order in orders:
            self.upsert_order(order)
        for engineer in engineers:
            self.upsert_engineer(engineer)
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

    def save_active_schedule(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Persist a newly approved active schedule with an incrementing version number."""
        if not self.ping():
            return None
        db = self._db()
        existing = db.active_schedule.find_one({"_id": "current"})
        next_version = int(existing.get("version", 0)) + 1 if existing else 1
        doc = {
            **payload,
            "version": next_version,
            "schedule_state": "ACTIVE",
            "approved_at": datetime.now(UTC).isoformat(),
        }
        db.active_schedule.replace_one({"_id": "current"}, {"_id": "current", **doc}, upsert=True)
        return doc

    def get_active_schedule(self) -> dict[str, Any] | None:
        """Return the currently approved active schedule, or None if none is assigned yet."""
        if not self.ping():
            return None
        return self._db().active_schedule.find_one({"_id": "current"}, {"_id": 0})


class InMemoryRepository:
    """Same interface as ``MongoRepository`` for running without a database.

    Everything works, but changes are lost when the server stops.
    """

    storage_label = "in-memory"

    def __init__(self) -> None:
        self.db_name = "in-memory"
        self.orders: dict[str, Order] = {}
        self.engineers: dict[str, Engineer] = {}
        self.runs: list[dict[str, Any]] = []
        self.audit_logs: list[dict[str, Any]] = []
        self.active_schedule: dict[str, Any] | None = None

    def ping(self) -> bool:
        return True

    def seed_if_empty(
        self, orders_dataset: OrdersDataset, engineers_dataset: EngineersDataset
    ) -> bool:
        if not self.orders:
            self.orders = {o.order_id: o for o in orders_dataset.orders}
        if not self.engineers:
            self.engineers = {e.engineer_id: e for e in engineers_dataset.engineers}
        return True

    def load_orders(self) -> list[Order] | None:
        return list(self.orders.values()) or None

    def upsert_order(self, order: Order) -> bool:
        self.orders[order.order_id] = order
        return True

    def delete_order(self, order_id: str) -> bool:
        return self.orders.pop(order_id, None) is not None

    def load_engineers(self) -> list[Engineer] | None:
        return list(self.engineers.values()) or None

    def upsert_engineer(self, engineer: Engineer) -> bool:
        self.engineers[engineer.engineer_id] = engineer
        return True

    def delete_engineer(self, engineer_id: str) -> bool:
        return self.engineers.pop(engineer_id, None) is not None

    def replace_data(self, orders: Sequence[Order], engineers: Sequence[Engineer]) -> bool:
        self.orders = {o.order_id: o for o in orders}
        self.engineers = {e.engineer_id: e for e in engineers}
        return True

    def save_run(self, payload: dict[str, Any]) -> bool:
        self.runs.insert(0, {**payload, "created_at": datetime.now(UTC).isoformat()})
        return True

    def list_runs(self, limit: int = 25) -> list[dict[str, Any]]:
        return self.runs[:limit]

    def save_audit_entries(self, scenario_id: str, entries: list[dict[str, Any]]) -> bool:
        now = datetime.now(UTC).isoformat()
        self.audit_logs = [
            {**entry, "scenario_id": scenario_id, "logged_at": now} for entry in entries
        ] + self.audit_logs
        return bool(entries)

    def list_audit_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.audit_logs[:limit]

    def save_active_schedule(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        version = int(self.active_schedule["version"]) + 1 if self.active_schedule else 1
        self.active_schedule = {
            **payload,
            "version": version,
            "schedule_state": "ACTIVE",
            "approved_at": datetime.now(UTC).isoformat(),
        }
        return self.active_schedule

    def get_active_schedule(self) -> dict[str, Any] | None:
        return self.active_schedule


def create_repository() -> MongoRepository | InMemoryRepository:
    """Use MongoDB when it is reachable, otherwise keep data in memory."""
    mongo = MongoRepository()
    if mongo.ping():
        return mongo
    logger.warning("MongoDB is not reachable; changes are kept in memory only.")
    return InMemoryRepository()
