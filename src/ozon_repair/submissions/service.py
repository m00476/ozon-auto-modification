"""Sequential orchestration for explicitly enabled Ozon title submission."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ozon_repair.domain.models import ScanTarget, TaskStatus
from ozon_repair.repair.input_evidence import InputStabilityFailed
from ozon_repair.repair.worker import (
    ConcurrentEdit,
    InvalidTitle,
    PageChanged,
    SubmissionResult,
)
from ozon_repair.repositories.submissions import SubmissionRepository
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
