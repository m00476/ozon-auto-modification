"""Idempotent persistence for error snapshots, repair tasks, and runs."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from ozon_repair.domain.models import TaskStatus
from ozon_repair.repair.state_machine import transition


@dataclass(frozen=True)
class StoredTask:
    id: int
    status: TaskStatus
    created: bool = False


class TaskRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]) -> None:
        self._connection_factory = connection_factory

    def upsert_discovered(
        self, shop_id: int, item_id: str, rule_version: str, original_name: str, error: str
    ) -> StoredTask:
        now = datetime.now(UTC).isoformat()
        connection = self._connection_factory()
        with connection:
            row = connection.execute(
                "SELECT id, status FROM repair_tasks "
                "WHERE shop_id=? AND item_id=? AND rule_version=?",
                (shop_id, item_id, rule_version),
            ).fetchone()
            if row is None:
                cursor = connection.execute(
                    """INSERT INTO repair_tasks
                    (shop_id,item_id,rule_version,original_name,status,last_error_message,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        shop_id,
                        item_id,
                        rule_version,
                        original_name,
                        TaskStatus.DISCOVERED,
                        error,
                        now,
                        now,
                    ),
                )
                return StoredTask(cursor.lastrowid, TaskStatus.DISCOVERED, created=True)
            status = TaskStatus(row[1])
            if status not in _PRESERVED_ON_RESCAN:
                connection.execute(
                    "UPDATE repair_tasks SET last_error_message=?, updated_at=? WHERE id=?",
                    (error, now, row[0]),
                )
            return StoredTask(row[0], status)

    def create_manual(
        self, *, shop_id: int, item_id: str, rule_version: str, original_name: str, reason: str
    ) -> StoredTask:
        task = self.upsert_discovered(shop_id, item_id, rule_version, original_name, reason)
        if task.status is not TaskStatus.DISCOVERED:
            return task

        connection = self._connection_factory()
        with connection:
            connection.execute(
                "UPDATE repair_tasks SET status=?, last_error_type=?, last_error_message=?, "
                "updated_at=? WHERE id=?",
                (TaskStatus.MANUAL, reason, reason, datetime.now(UTC).isoformat(), task.id),
            )
        return StoredTask(task.id, TaskStatus.MANUAL, created=task.created)

    def get(self, task_id: int) -> StoredTask:
        connection = self._connection_factory()
        row = connection.execute(
            "SELECT id, status FROM repair_tasks WHERE id=?", (task_id,)
        ).fetchone()
        if row is None:
            raise KeyError(task_id)
        return StoredTask(row[0], TaskStatus(row[1]))

    def set_status(self, task_id: int, target: TaskStatus) -> StoredTask:
        connection = self._connection_factory()
        with connection:
            row = connection.execute(
                "SELECT status FROM repair_tasks WHERE id=?", (task_id,)
            ).fetchone()
            if row is None:
                raise KeyError(task_id)
            status = transition(TaskStatus(row[0]), target)
            connection.execute(
                "UPDATE repair_tasks SET status=?, updated_at=? WHERE id=?",
                (status, datetime.now(UTC).isoformat(), task_id),
            )
            return StoredTask(task_id, status)


_PRESERVED_ON_RESCAN = frozenset(
    {
        TaskStatus.SUBMITTED,
        TaskStatus.UNDER_REVIEW,
        TaskStatus.SUCCEEDED,
        TaskStatus.MANUAL,
        TaskStatus.TRANSLATION_ERROR,
        TaskStatus.PAGE_CHANGED,
        TaskStatus.SUBMISSION_FAILED,
        TaskStatus.REVIEW_FAILED,
        TaskStatus.RETRY_EXHAUSTED,
    }
)
