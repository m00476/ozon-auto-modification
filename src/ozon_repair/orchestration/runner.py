"""Turn safe Ozon validation scans into local repair tasks."""

import asyncio
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Awaitable, Callable, Protocol

from ozon_repair.domain.models import ProductError
from ozon_repair.orchestration.safety import Action, SafetyPolicy
from ozon_repair.ozon.classifier import ClassificationDecision, TitleErrorClassifier
from ozon_repair.repositories.tasks import StoredTask, TaskRepository


class ProductErrorScanner(Protocol):
    def scan(self, *, company_id: str) -> AsyncIterator[ProductError]: ...


class ErrorSnapshotRepository(Protocol):
    def upsert(self, error: ProductError) -> None: ...


@dataclass(frozen=True)
class ScanSummary:
    products_seen: int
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
        product_ids: set[str] = set()
        async for error in self._scanner.scan(company_id=company_id):
            errors_seen += 1
            product_ids.add(error.item_id)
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
        return ScanSummary(
            products_seen=len(product_ids), errors_seen=errors_seen, tasks_created=tasks_created
        )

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


class AccountWorkflow(Protocol):
    """One account's guarded scan-to-verification workflow."""

    async def check_login(self, account_id: int) -> bool: ...

    async def verify_shop_context(self, account_id: int) -> None: ...

    async def scan(self, account_id: int) -> None: ...

    async def classify(self, account_id: int) -> None: ...

    async def translate(self, account_id: int) -> None: ...

    async def repair(self, account_id: int, max_submissions: int) -> int: ...

    async def schedule_verification(self, account_id: int) -> None: ...


class AccountRunState(StrEnum):
    WAITING_FOR_LOGIN = "waiting_for_login"
    COMPLETED = "completed"
    LIMIT_REACHED = "limit_reached"
    FAILED = "failed"
    CIRCUIT_OPEN = "circuit_open"


@dataclass(frozen=True)
class AccountRunResult:
    account_id: int
    state: AccountRunState
    submissions: int = 0


class HttpStatusError(RuntimeError):
    """Workflow dependency failure with an HTTP status safe to classify."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class AccountRunner:
    """Run accounts independently while stopping unsafe browser submissions."""

    def __init__(
        self,
        *,
        workflow_for_account: Callable[[int], AccountWorkflow],
        safety_policy: SafetyPolicy,
        per_account_submission_limit: int,
        daily_submission_limit: int,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if per_account_submission_limit < 0 or daily_submission_limit < 0:
            raise ValueError("submission limits cannot be negative")
        self._workflow_for_account = workflow_for_account
        self._safety_policy = safety_policy
        self._per_account_submission_limit = per_account_submission_limit
        self._daily_submission_limit = daily_submission_limit
        self._sleep = sleep
        self._daily_submissions = 0
        self._account_submissions: dict[int, int] = {}

    async def run_accounts(self, account_ids: list[int]) -> dict[int, AccountRunResult]:
        results: dict[int, AccountRunResult] = {}
        for account_id in account_ids:
            results[account_id] = await self.run_account(account_id)
        return results

    async def run_account(self, account_id: int) -> AccountRunResult:
        if self._safety_policy.circuit_open:
            return AccountRunResult(account_id, AccountRunState.CIRCUIT_OPEN)

        workflow = self._workflow_for_account(account_id)
        try:
            authenticated = await self._run_stage(workflow.check_login, account_id)
            if not authenticated:
                return AccountRunResult(account_id, AccountRunState.WAITING_FOR_LOGIN)
            await self._run_stage(workflow.verify_shop_context, account_id)
            await self._run_stage(workflow.scan, account_id)
            await self._run_stage(workflow.classify, account_id)
            await self._run_stage(workflow.translate, account_id)
            remaining_budget = self._remaining_submission_budget(account_id)
            if remaining_budget == 0:
                return AccountRunResult(account_id, AccountRunState.LIMIT_REACHED)
            submissions = await self._run_stage(
                lambda _: workflow.repair(account_id, remaining_budget), account_id
            )
            if not isinstance(submissions, int) or not 0 <= submissions <= remaining_budget:
                raise ValueError("repair submission count exceeds the enforced budget")
            self._daily_submissions += submissions
            self._account_submissions[account_id] = (
                self._account_submissions.get(account_id, 0) + submissions
            )
            await self._run_stage(workflow.schedule_verification, account_id)
            return AccountRunResult(account_id, AccountRunState.COMPLETED, submissions)
        except HttpStatusError as error:
            if self._safety_policy.for_http_status(error.status_code) is Action.WAIT_FOR_LOGIN:
                return AccountRunResult(account_id, AccountRunState.WAITING_FOR_LOGIN)
            return self._failed_result(account_id, f"http_{error.status_code}")
        except TimeoutError:
            return self._failed_result(account_id, "timeout")
        except Exception as error:
            return self._failed_result(account_id, self._failure_class(error))

    async def _run_stage(
        self, stage: Callable[[int], Awaitable[object]], account_id: int
    ) -> object:
        attempt = 1
        while True:
            try:
                return await stage(account_id)
            except HttpStatusError as error:
                action = self._safety_policy.for_http_status(error.status_code, attempt=attempt)
                if action is Action.WAIT_FOR_LOGIN:
                    raise
                if action is not Action.RETRY:
                    raise
                await self._sleep(
                    self._safety_policy.retry_delay_seconds(error.status_code, attempt=attempt)
                )
            except TimeoutError:
                if self._safety_policy.for_timeout(attempt=attempt) is not Action.RETRY:
                    raise
                await self._sleep(float(2 ** (attempt - 1)))
            attempt += 1

    def _remaining_submission_budget(self, account_id: int) -> int:
        return min(
            self._per_account_submission_limit - self._account_submissions.get(account_id, 0),
            self._daily_submission_limit - self._daily_submissions,
        )

    def _failed_result(self, account_id: int, failure_class: str) -> AccountRunResult:
        self._safety_policy.record_failure(failure_class)
        state = (
            AccountRunState.CIRCUIT_OPEN
            if self._safety_policy.circuit_open
            else AccountRunState.FAILED
        )
        return AccountRunResult(account_id, state)

    @staticmethod
    def _failure_class(error: Exception) -> str:
        message = str(error).lower()
        if "selector" in message or "page" in message:
            return "selector_missing"
        if "rule" in message:
            return "rule_conflict"
        if "translation" in message:
            return "translation_failed"
        return type(error).__name__.lower()
