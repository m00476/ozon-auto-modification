import sqlite3

from ozon_repair.db import migrate
from ozon_repair.repositories.tasks import TaskRepository


def test_upsert_discovered_is_idempotent() -> None:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    conn.execute(
        "INSERT INTO accounts(account_code,email_hint,user_data_dir,status,created_at) "
        "VALUES(?,?,?,?,?)",
        ("a", "x***@mail", "profile-a", "authenticated", "2026-07-14T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO shops(account_id,company_id,display_name) VALUES(?,?,?)", (1, "shop", "Shop")
    )
    repository = TaskRepository(lambda: conn)
    first = repository.upsert_discovered(1, "item-1", "title-v1", "Original", "error one")
    second = repository.upsert_discovered(1, "item-1", "title-v1", "Original", "error two")
    assert first.id == second.id
    assert conn.execute("SELECT count(*) FROM repair_tasks").fetchone()[0] == 1
