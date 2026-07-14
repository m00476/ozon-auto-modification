"""Turn safe Ozon validation scans into local repair tasks."""

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Protocol

from ozon_repair.domain.models import ProductError
from ozon_repair.ozon.classifier import ClassificationDecision, TitleErrorClassifier
from ozon_repair.repositories.tasks import StoredTask, TaskRepository


class ProductErrorScanner(Protocol):
    def scan(self, *, company_id: str) -> AsyncIterator[ProductError]: ...


class ErrorSnapshotRepository(Protocol):
    def upsert(self, error: ProductError) -> None: ...


@dataclass(frozen=True)
class ScanSummary:
    errors_seen: int
    tasks_created: int


class ScanRunner:
    def __init__(
        self,
        *,
        scanner: ProductErrorScanner,
        classifier: TitleErrorClassifier,
        snapshot_repository: ErrorSnapshotRepository,
        task_repository: TaskRepository,
        shop_company_ids: Mapping[int, str],
    ) -> None:
        self._scanner = scanner
        self._classifier = classifier
        self._snapshot_repository = snapshot_repository
        self._task_repository = task_repository
        self._shop_company_ids = shop_company_ids

    async def scan_shop(self, *, shop_id: int) -> ScanSummary:
        company_id = self._shop_company_ids[shop_id]
        errors_seen = 0
        tasks_created = 0
        async for error in self._scanner.scan(company_id=company_id):
            errors_seen += 1
            snapshot = ProductError(
                shop_id=shop_id,
                item_id=error.item_id,
                offer_id=error.offer_id,
                current_name=error.current_name,
                chinese_category=error.chinese_category,
                error_code=error.error_code,
                attribute_id=error.attribute_id,
                attribute_name=error.attribute_name,
                description=error.description,
                discovered_at=error.discovered_at,
            )
            self._snapshot_repository.upsert(snapshot)
            decision = self._classify(snapshot)
            task = self._task_for(snapshot, decision)
            creates_repair = decision.supported and bool(snapshot.chinese_category.strip())
            if task is not None and task.created and creates_repair:
                tasks_created += 1
        return ScanSummary(errors_seen=errors_seen, tasks_created=tasks_created)

    def _classify(self, error: ProductError) -> ClassificationDecision:
        return self._classifier.classify(
            {
                "code": error.error_code,
                "attribute_id": error.attribute_id,
                "attribute_name": error.attribute_name,
                "description": error.description,
            }
        )

    def _task_for(
        self, error: ProductError, decision: ClassificationDecision
    ) -> StoredTask | None:
        if decision.supported:
            if not error.chinese_category.strip():
                return self._task_repository.create_manual(
                    shop_id=error.shop_id,
                    item_id=error.item_id,
                    rule_version=decision.rule_version or "",
                    original_name=error.current_name,
                    reason="missing_chinese_category",
                )
            return self._task_repository.upsert_discovered(
                error.shop_id,
                error.item_id,
                decision.rule_version or "",
                error.current_name,
                error.description,
            )
        if decision.reason == "rule_conflict":
            return self._task_repository.create_manual(
                shop_id=error.shop_id,
                item_id=error.item_id,
                rule_version="title-v1",
                original_name=error.current_name,
                reason="rule_conflict",
            )
        return None
