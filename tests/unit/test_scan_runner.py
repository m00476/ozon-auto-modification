import pytest

from ozon_repair.domain.models import TaskStatus
from ozon_repair.orchestration.runner import ScanRunner


@pytest.mark.asyncio
async def test_scan_runner_creates_only_supported_repair_tasks(deps) -> None:
    summary = await ScanRunner(**vars(deps)).scan_shop(shop_id=1)

    assert summary.errors_seen == 3
    assert summary.products_seen == 3
    assert summary.tasks_created == 1
    assert deps.task_repository.manual_count == 2
    assert deps.snapshot_repository.snapshot_count == 3


@pytest.mark.asyncio
async def test_scan_runner_snapshots_every_error_but_creates_one_task_per_product(deps) -> None:
    deps.scanner.errors.append(deps.scanner.errors[0])

    summary = await ScanRunner(**vars(deps)).scan_shop(shop_id=1)

    assert summary.errors_seen == 4
    assert summary.products_seen == 3
    assert summary.tasks_created == 1
    assert deps.snapshot_repository.snapshot_count == 4


@pytest.mark.asyncio
async def test_scan_runner_preserves_submitted_and_terminal_tasks_on_rescan(deps) -> None:
    runner = ScanRunner(**vars(deps))
    await runner.scan_shop(shop_id=1)
    task = deps.task_repository.upsert_discovered(
        1, "item-supported", "title-v1", "Исходное название", "old error"
    )
    deps.task_repository.set_status(task.id, TaskStatus.AWAITING_TRANSLATION)
    deps.task_repository.set_status(task.id, TaskStatus.READY)
    deps.task_repository.set_status(task.id, TaskStatus.PROCESSING)
    deps.task_repository.set_status(task.id, TaskStatus.SUBMITTED)

    summary = await runner.scan_shop(shop_id=1)

    assert summary.tasks_created == 0
    assert deps.task_repository.get(task.id).status is TaskStatus.SUBMITTED
