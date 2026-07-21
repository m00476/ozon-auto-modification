"""Sequential orchestration for explicitly enabled Ozon title submission."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from ozon_repair.browser.shop_context import CompanyMismatch
from ozon_repair.domain.models import ScanTarget, TaskStatus
from ozon_repair.repair.browser_requests import ResponseContractMismatch
from ozon_repair.repair.input_evidence import InputStabilityFailed
from ozon_repair.repair.worker import (
    ConcurrentEdit,
    InvalidTitle,
    PageChanged,
    SubmissionResult,
)
from ozon_repair.repositories.submissions import SubmissionConflict, SubmissionRepository
from ozon_repair.submissions.errors import (
    FatalSubmissionError,
    SafePreflightTemporaryError,
    SubmissionContractChanged,
    SubmissionRejected,
)
from ozon_repair.submissions.models import (
    SubmissionItem,
    SubmissionRunDetail,
    SubmissionState,
)


@dataclass(frozen=True)
class SubmissionHooks:
    draft_saved: Callable[[dict[str, object]], None]
    submission_started: Callable[[dict[str, object]], None]
    diagnostic_observed: Callable[[dict[str, object]], None] = lambda evidence: None


class AttemptKind(StrEnum):
    SUCCESS = "success"
    BUSINESS_FAILURE = "business_failure"
    SYSTEM_FAILURE = "system_failure"
    FATAL_FAILURE = "fatal_failure"


class SubmissionWorker(Protocol):
    async def submit(
        self,
        *,
        item_id: str,
        expected_old_name: str,
        new_name: str,
        company_id: str,
        offer_id: str,
    ) -> SubmissionResult: ...


class WorkerFactory(Protocol):
    def __call__(
        self, target: ScanTarget, hooks: SubmissionHooks
    ) -> SubmissionWorker: ...


class SubmissionService:
    """Submit one canary, then a confirmed remainder without retries."""

    def __init__(
        self,
        *,
        repository: SubmissionRepository,
        worker_factory: WorkerFactory,
        company_id_for_target: Callable[[ScanTarget], str],
        redact: Callable[[str], str],
    ) -> None:
        self._repository = repository
        self._worker_factory = worker_factory
        self._company_id_for_target = company_id_for_target
        self._redact = redact

    async def submit_canary(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionRunDetail:
        run = self._repository.create(target, review_batch_id)
        item = self._repository.claim_canary(run.id)
        return await self._submit_item(target, run.id, item)

    async def run_single_diagnostic(self, run_id: int) -> SubmissionRunDetail:
        detail = self._repository.get(run_id)
        if (
            detail.run.state is not SubmissionState.CANARY_RUNNING
            or detail.run.canary_task_id is None
            or detail.run.total_count != 1
            or len(detail.items) != 1
        ):
            raise SubmissionConflict("Single-item diagnostic run is invalid")
        target = ScanTarget(detail.run.account_id, detail.run.shop_id)
        item = self._repository.claim_canary(run_id)
        detail = await self._submit_item(target, run_id, item)
        if detail.run.state is SubmissionState.AWAITING_CANARY_CONFIRMATION:
            self._repository.request_stop(run_id)
            detail = self._repository.get(run_id)
        return detail

    async def confirm_and_continue(
        self, run_id: int, reviewer_name: str
    ) -> SubmissionRunDetail:
        run = self._repository.confirm_canary(run_id, reviewer_name)
        target = ScanTarget(run.account_id, run.shop_id)
        while True:
            item = self._repository.claim_next(run_id)
            if item is None:
                return self._repository.get(run_id)
            detail = await self._submit_item(target, run_id, item)
            if detail.run.state is not SubmissionState.RUNNING:
                return detail

    async def run_batch(self, run_id: int) -> SubmissionRunDetail:
        detail = self._repository.get(run_id)
        if (
            detail.run.state is not SubmissionState.RUNNING
            or detail.run.canary_task_id is not None
        ):
            raise SubmissionConflict("Bounded submission run is not running")
        target = ScanTarget(detail.run.account_id, detail.run.shop_id)
        consecutive_system_errors = 0
        while True:
            item = self._repository.claim_next(run_id)
            if item is None:
                return self._repository.get(run_id)
            detail, kind = await self._submit_bounded_item(
                target,
                run_id,
                item,
                consecutive_system_errors=consecutive_system_errors,
            )
            if kind is AttemptKind.SYSTEM_FAILURE:
                consecutive_system_errors += 1
            else:
                consecutive_system_errors = 0
            if detail.run.state is not SubmissionState.RUNNING:
                return detail

    async def run_three_item_pilot(self, run_id: int) -> SubmissionRunDetail:
        detail = self._repository.get(run_id)
        if (
            detail.run.state is not SubmissionState.RUNNING
            or detail.run.canary_task_id is not None
            or detail.run.total_count != 3
            or len(detail.items) != 3
        ):
            raise SubmissionConflict(
                "Three-item pilot must contain exactly three items"
            )
        return await self.run_batch(run_id)

    def request_stop(self, run_id: int) -> SubmissionRunDetail:
        self._repository.request_stop(run_id)
        return self._repository.get(run_id)

    def get(self, run_id: int) -> SubmissionRunDetail:
        return self._repository.get(run_id)

    async def _submit_item(
        self, target: ScanTarget, run_id: int, item: SubmissionItem
    ) -> SubmissionRunDetail:
        hooks = SubmissionHooks(
            draft_saved=lambda evidence: self._repository.record_draft_saved(
                run_id, item.task_id, evidence
            ),
            submission_started=lambda evidence: (
                self._repository.record_submission_started(
                    run_id, item.task_id, evidence
                )
            ),
            diagnostic_observed=lambda evidence: (
                self._repository.record_diagnostic_evidence(
                    run_id, item.task_id, evidence
                )
            ),
        )
        worker = self._worker_factory(target, hooks)
        company_id = self._company_id_for_target(target)
        try:
            result = await worker.submit(
                item_id=item.item_id,
                expected_old_name=item.original_name,
                new_name=item.proposed_name,
                company_id=company_id,
                offer_id=item.offer_id,
            )
        except InputStabilityFailed as error:
            self._repository.record_failure(
                run_id,
                item.task_id,
                uncertain=False,
                error_type=type(error).__name__,
                error_message=self._redact(str(error)),
                task_status=TaskStatus.PAGE_CHANGED,
                evidence={"preclick_input": error.evidence},
            )
        except SubmissionContractChanged as error:
            self._repository.record_failure(
                run_id,
                item.task_id,
                uncertain=True,
                error_type=type(error).__name__,
                error_message=self._redact(str(error)),
                evidence={"contract_failure": error.evidence},
            )
        except (ConcurrentEdit, InvalidTitle, PageChanged) as error:
            self._repository.record_failure(
                run_id,
                item.task_id,
                uncertain=False,
                error_type=type(error).__name__,
                error_message=self._redact(str(error)),
                task_status=TaskStatus.PAGE_CHANGED,
            )
        except Exception as error:
            self._repository.record_failure(
                run_id,
                item.task_id,
                uncertain=True,
                error_type=type(error).__name__,
                error_message=self._redact(str(error)),
            )
        else:
            if result is SubmissionResult.ACCEPTED:
                self._repository.record_submitted(run_id, item.task_id)
            else:
                update_ack = (
                    False
                    if result is SubmissionResult.FAILED_UPDATE_ACK
                    else True
                )
                draft_ack = (
                    False
                    if result is SubmissionResult.FAILED_DRAFT_ACK
                    else None
                )
                self._repository.record_failure(
                    run_id,
                    item.task_id,
                    uncertain=True,
                    error_type="IncompleteAcknowledgement",
                    error_message=result.value,
                    update_ack=update_ack,
                    draft_ack=draft_ack,
                )
        return self._repository.get(run_id)

    async def _submit_bounded_item(
        self,
        target: ScanTarget,
        run_id: int,
        item: SubmissionItem,
        *,
        consecutive_system_errors: int,
    ) -> tuple[SubmissionRunDetail, AttemptKind]:
        hooks = SubmissionHooks(
            draft_saved=lambda evidence: self._repository.record_draft_saved(
                run_id, item.task_id, evidence
            ),
            submission_started=lambda evidence: (
                self._repository.record_submission_started(
                    run_id, item.task_id, evidence
                )
            ),
            diagnostic_observed=lambda evidence: (
                self._repository.record_diagnostic_evidence(
                    run_id, item.task_id, evidence
                )
            ),
        )
        company_id = self._company_id_for_target(target)
        for attempt in range(2):
            worker = self._worker_factory(target, hooks)
            try:
                result = await worker.submit(
                    item_id=item.item_id,
                    expected_old_name=item.original_name,
                    new_name=item.proposed_name,
                    company_id=company_id,
                    offer_id=item.offer_id,
                )
            except SafePreflightTemporaryError as error:
                if attempt == 0:
                    continue
                next_count = consecutive_system_errors + 1
                self._repository.record_failure(
                    run_id,
                    item.task_id,
                    uncertain=False,
                    error_type=type(error).__name__,
                    error_message=self._bounded_error_message(error),
                    task_status=TaskStatus.PAGE_CHANGED,
                    continue_run=next_count < 3,
                )
                return self._repository.get(run_id), AttemptKind.SYSTEM_FAILURE
            except InputStabilityFailed as error:
                self._repository.record_failure(
                    run_id,
                    item.task_id,
                    uncertain=False,
                    error_type=type(error).__name__,
                    error_message=self._bounded_error_message(error),
                    task_status=TaskStatus.PAGE_CHANGED,
                    evidence={"preclick_input": error.evidence},
                    continue_run=True,
                )
                return self._repository.get(run_id), AttemptKind.BUSINESS_FAILURE
            except (ConcurrentEdit, InvalidTitle, PageChanged, SubmissionRejected) as error:
                self._repository.record_failure(
                    run_id,
                    item.task_id,
                    uncertain=False,
                    error_type=type(error).__name__,
                    error_message=self._bounded_error_message(error),
                    task_status=TaskStatus.PAGE_CHANGED,
                    continue_run=True,
                )
                return self._repository.get(run_id), AttemptKind.BUSINESS_FAILURE
            except CompanyMismatch as error:
                self._repository.record_failure(
                    run_id,
                    item.task_id,
                    uncertain=False,
                    error_type=type(error).__name__,
                    error_message=self._bounded_error_message(error),
                    task_status=TaskStatus.PAGE_CHANGED,
                    continue_run=False,
                )
                return self._repository.get(run_id), AttemptKind.FATAL_FAILURE
            except SubmissionContractChanged as error:
                self._repository.record_failure(
                    run_id,
                    item.task_id,
                    uncertain=False,
                    error_type=type(error).__name__,
                    error_message=self._bounded_error_message(error),
                    task_status=TaskStatus.PAGE_CHANGED,
                    evidence={"contract_failure": error.evidence},
                    continue_run=False,
                )
                return self._repository.get(run_id), AttemptKind.FATAL_FAILURE
            except (ResponseContractMismatch, FatalSubmissionError) as error:
                self._repository.record_failure(
                    run_id,
                    item.task_id,
                    uncertain=True,
                    error_type=type(error).__name__,
                    error_message=self._bounded_error_message(error),
                    continue_run=False,
                )
                return self._repository.get(run_id), AttemptKind.FATAL_FAILURE
            except Exception as error:
                next_count = consecutive_system_errors + 1
                self._repository.record_failure(
                    run_id,
                    item.task_id,
                    uncertain=True,
                    error_type=type(error).__name__,
                    error_message=self._bounded_error_message(error),
                    continue_run=next_count < 3,
                )
                return self._repository.get(run_id), AttemptKind.SYSTEM_FAILURE
            else:
                if result is SubmissionResult.ACCEPTED:
                    self._repository.record_submitted(run_id, item.task_id)
                    return self._repository.get(run_id), AttemptKind.SUCCESS
                next_count = consecutive_system_errors + 1
                self._repository.record_failure(
                    run_id,
                    item.task_id,
                    uncertain=True,
                    error_type="IncompleteAcknowledgement",
                    error_message=result.value,
                    update_ack=(
                        False
                        if result is SubmissionResult.FAILED_UPDATE_ACK
                        else True
                    ),
                    draft_ack=(
                        False
                        if result is SubmissionResult.FAILED_DRAFT_ACK
                        else None
                    ),
                    continue_run=next_count < 3,
                )
                return self._repository.get(run_id), AttemptKind.SYSTEM_FAILURE
        raise AssertionError("unreachable bounded retry state")

    def _bounded_error_message(self, error: Exception) -> str:
        message = self._redact(str(error)).strip()
        return message or type(error).__name__
