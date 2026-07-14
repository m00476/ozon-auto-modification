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
                return StoredTask(cursor.lastrowid, TaskStatus.DISCOVERED)
            status = TaskStatus(row[1])
            if status not in {TaskStatus.SUBMITTED, TaskStatus.UNDER_REVIEW, TaskStatus.SUCCEEDED}:
                connection.execute(
                    "UPDATE repair_tasks SET last_error_message=?, updated_at=? WHERE id=?",
                    (error, now, row[0]),
                )
            return StoredTask(row[0], status)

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
