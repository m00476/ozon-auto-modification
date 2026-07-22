from dataclasses import replace
from datetime import UTC, datetime

import pytest

from ozon_repair.browser.shop_context import CompanyMismatch
from ozon_repair.domain.models import ScanTarget, TaskStatus
from ozon_repair.repair.browser_requests import ResponseContractMismatch
from ozon_repair.repair.input_evidence import InputStabilityFailed
from ozon_repair.repair.real_diagnostic import (
    RealSubmissionOutcomeUnknown,
    RealTitleSubmitter,
)
from ozon_repair.repair.worker import (
    ConcurrentEdit,
    InvalidTitle,
    PageChanged,
    PreclickPageChanged,
    SubmissionResult,
)
from ozon_repair.repositories.submissions import SubmissionConflict
from ozon_repair.submissions.errors import (
    FatalSubmissionError,
    SafePreflightTemporaryError,
    SubmissionContractChanged,
    SubmissionRejected,
)
from ozon_repair.submissions.models import (
    SubmissionItem,
    SubmissionItemState,
    SubmissionRun,
    SubmissionRunDetail,
    SubmissionState,
)
from ozon_repair.submissions.service import SubmissionHooks, SubmissionService

NOW = datetime(2026, 7, 15, tzinfo=UTC)


def _item(task_id: int, position: int) -> SubmissionItem:
    return SubmissionItem(
        run_id=1,
        task_id=task_id,
        position=position,
        item_id=f"item-{task_id}",
        offer_id=f"offer-{task_id}",
        original_name=f"Old {task_id}",
        proposed_name=f"New {task_id}",
        state=SubmissionItemState.PENDING,
        update_ack=None,
        draft_ack=None,
        started_at=None,
        finished_at=None,
        error_type=None,
        error_message=None,
    )


def _run(state: SubmissionState = SubmissionState.CANARY_RUNNING) -> SubmissionRun:
    return SubmissionRun(
        id=1,
        review_batch_id=1,
        account_id=1,
        shop_id=1,
        candidate_digest="digest",
        state=state,
        total_count=3,
        canary_task_id=1,
        stop_requested=False,
        confirmed_by=None,
        created_at=NOW,
        updated_at=NOW,
        canary_confirmed_at=None,
        completed_at=None,
        last_error_type=None,
        last_error_message=None,
    )


class FakeSubmissionRepository:
    def __init__(self) -> None:
        self.run = _run()
        self.items = [_item(1, 1), _item(2, 2), _item(3, 3)]
        self.next_items = self.items[1:].copy()
        self.claim_next_calls = 0
        self.submitted: list[int] = []
        self.failures: list[tuple[int, bool, TaskStatus]] = []
        self.failure_decisions: list[tuple[int, str, bool]] = []
        self.failure_evidence: list[dict[str, object] | None] = []
        self.has_continuable_failure = False
        self.events: list[tuple[str, int]] = []
        self.diagnostics: list[tuple[int, dict[str, object]]] = []
        self.stop_calls: list[int] = []

    @classmethod
    def for_bounded_batch(cls, *, total: int) -> "FakeSubmissionRepository":
        repository = cls()
        repository.run = replace(
            repository.run,
            state=SubmissionState.RUNNING,
            total_count=total,
            canary_task_id=None,
            confirmed_by="马允杰",
            canary_confirmed_at=NOW,
        )
        repository.items = [
            _item(task_id, task_id) for task_id in range(1, total + 1)
        ]
        repository.next_items = repository.items.copy()
        return repository

    def create(self, target: ScanTarget, review_batch_id: int) -> SubmissionRun:
        assert target == ScanTarget(1, 1)
        assert review_batch_id == 1
        return self.run

    def claim_canary(self, run_id: int) -> SubmissionItem:
        assert run_id == 1
        self.events.append(("claim", 1))
        return replace(self.items[0], state=SubmissionItemState.PROCESSING)

    def record_draft_saved(
        self, run_id: int, task_id: int, evidence: dict[str, object]
    ) -> None:
        assert run_id == 1 and evidence["endpoint"] == "/api/draft_storage/update"
        self.events.append(("draft_saved", task_id))

    def record_submission_started(
        self, run_id: int, task_id: int, evidence: dict[str, object]
    ) -> None:
        assert run_id == 1 and evidence["item_id"] == f"item-{task_id}"
        self.events.append(("submission_started", task_id))

    def record_diagnostic_evidence(
        self, run_id: int, task_id: int, evidence: dict[str, object]
    ) -> None:
        assert run_id == 1
        self.diagnostics.append((task_id, evidence))
        self.events.append(("diagnostic", task_id))

    def record_submitted(self, run_id: int, task_id: int) -> SubmissionRun:
        assert run_id == 1
        self.submitted.append(task_id)
        self.events.append(("submitted", task_id))
        state = (
            SubmissionState.AWAITING_CANARY_CONFIRMATION
            if self.run.state is SubmissionState.CANARY_RUNNING
            and self.run.canary_task_id == task_id
            else SubmissionState.RUNNING
        )
        self.run = replace(self.run, state=state)
        return self.run

    def record_failure(
        self,
        run_id: int,
        task_id: int,
        *,
        uncertain: bool,
        error_type: str,
        error_message: str,
        task_status: TaskStatus = TaskStatus.SUBMISSION_FAILED,
        update_ack: bool | None = None,
        draft_ack: bool | None = None,
        evidence: dict[str, object] | None = None,
        continue_run: bool = False,
    ) -> SubmissionRun:
        assert run_id == 1
        assert error_type
        assert error_message
        if error_type == "IncompleteAcknowledgement":
            assert update_ack is not None
        self.failures.append((task_id, uncertain, task_status))
        self.failure_decisions.append((task_id, error_type, continue_run))
        self.failure_evidence.append(evidence)
        self.has_continuable_failure |= continue_run
        self.run = replace(
            self.run,
            state=(
                SubmissionState.COMPLETED_WITH_FAILURES
                if continue_run and not self.next_items
                else SubmissionState.RUNNING
                if continue_run
                else
                SubmissionState.STOPPED_UNCERTAIN
                if uncertain
                else SubmissionState.STOPPED
            ),
        )
        return self.run

    def confirm_canary(self, run_id: int, reviewer_name: str) -> SubmissionRun:
        assert run_id == 1
        self.run = replace(
            self.run,
            state=SubmissionState.RUNNING,
            confirmed_by=reviewer_name,
        )
        return self.run

    def claim_next(self, run_id: int) -> SubmissionItem | None:
        assert run_id == 1
        self.claim_next_calls += 1
        if not self.next_items:
            self.run = replace(
                self.run,
                state=(
                    SubmissionState.COMPLETED_WITH_FAILURES
                    if self.has_continuable_failure
                    else SubmissionState.COMPLETED
                ),
            )
            return None
        return replace(self.next_items.pop(0), state=SubmissionItemState.PROCESSING)

    def request_stop(self, run_id: int) -> SubmissionRun:
        assert run_id == 1
        self.stop_calls.append(run_id)
        self.run = replace(self.run, state=SubmissionState.STOPPED)
        return self.run

    def get(self, run_id: int) -> SubmissionRunDetail:
        assert run_id == 1
        return SubmissionRunDetail(self.run, tuple(self.items))


class FakeWorker:
    def __init__(
        self,
        outcomes: dict[int, object],
        *,
        post_click_outcomes: dict[int, Exception] | None = None,
        emit_diagnostic: bool = False,
    ) -> None:
        self.outcomes = outcomes
        self.post_click_outcomes = post_click_outcomes or {}
        self.emit_diagnostic = emit_diagnostic
        self.calls: list[tuple[int, str]] = []
        self.offer_ids: list[str] = []
        self.hooks: SubmissionHooks | None = None

    async def submit(
        self,
        *,
        item_id: str,
        expected_old_name: str,
        new_name: str,
        company_id: str,
        offer_id: str,
    ) -> SubmissionResult:
        task_id = int(item_id.rsplit("-", 1)[1])
        assert expected_old_name == f"Old {task_id}"
        assert new_name == f"New {task_id}"
        self.calls.append((task_id, company_id))
        self.offer_ids.append(offer_id)
        outcome = self.outcomes.get(task_id, SubmissionResult.ACCEPTED)
        if isinstance(outcome, Exception):
            raise outcome
        assert self.hooks is not None
        self.hooks.draft_saved(
            {"endpoint": "/api/draft_storage/update", "status": 200}
        )
        self.hooks.submission_started(
            {"item_id": item_id, "changed_paths": ["name"]}
        )
        post_click_outcome = self.post_click_outcomes.get(task_id)
        if post_click_outcome is not None:
            raise post_click_outcome
        if self.emit_diagnostic:
            self.hooks.diagnostic_observed(
                {
                    "item_id": item_id,
                    "click_count": 1,
                    "outcome": "accepted",
                    "contract": {"events": []},
                }
            )
        assert isinstance(outcome, SubmissionResult)
        return outcome


def _service(
    repository: FakeSubmissionRepository, worker: FakeWorker
) -> SubmissionService:
    def worker_factory(target: ScanTarget, hooks: SubmissionHooks) -> FakeWorker:
        worker.hooks = hooks
        return worker

    return SubmissionService(
        repository=repository,
        worker_factory=worker_factory,
        company_id_for_target=lambda target: "company-1",
        redact=lambda value: value,
    )


@pytest.mark.asyncio
async def test_canary_submits_once_then_pauses() -> None:
    repository = FakeSubmissionRepository()
    worker = FakeWorker({})

    result = await _service(repository, worker).submit_canary(
        ScanTarget(1, 1), review_batch_id=1
    )

    assert result.run.state is SubmissionState.AWAITING_CANARY_CONFIRMATION
    assert worker.calls == [(1, "company-1")]
    assert worker.offer_ids == ["offer-1"]
    assert repository.claim_next_calls == 0
    assert repository.submitted == [1]
    assert repository.events == [
        ("claim", 1),
        ("draft_saved", 1),
        ("submission_started", 1),
        ("submitted", 1),
    ]


@pytest.mark.asyncio
async def test_canary_persists_diagnostic_evidence_before_submitted_state() -> None:
    repository = FakeSubmissionRepository()
    worker = FakeWorker({}, emit_diagnostic=True)

    result = await _service(repository, worker).submit_canary(
        ScanTarget(1, 1), review_batch_id=1
    )

    assert result.run.state is SubmissionState.AWAITING_CANARY_CONFIRMATION
    assert repository.claim_next_calls == 0
    assert repository.diagnostics == [
        (
            1,
            {
                "item_id": "item-1",
                "click_count": 1,
                "outcome": "accepted",
                "contract": {"events": []},
            },
        )
    ]
    assert repository.events == [
        ("claim", 1),
        ("draft_saved", 1),
        ("submission_started", 1),
        ("diagnostic", 1),
        ("submitted", 1),
    ]


@pytest.mark.asyncio
async def test_failed_acknowledgement_is_uncertain_and_stops() -> None:
    repository = FakeSubmissionRepository()
    worker = FakeWorker({1: SubmissionResult.FAILED_DRAFT_ACK})

    result = await _service(repository, worker).submit_canary(
        ScanTarget(1, 1), review_batch_id=1
    )

    assert result.run.state is SubmissionState.STOPPED_UNCERTAIN
    assert repository.failures == [(1, True, TaskStatus.SUBMISSION_FAILED)]
    assert repository.claim_next_calls == 0


@pytest.mark.asyncio
async def test_preclick_page_change_is_definite_failure() -> None:
    repository = FakeSubmissionRepository()
    worker = FakeWorker({1: PageChanged("name input missing")})

    result = await _service(repository, worker).submit_canary(
        ScanTarget(1, 1), review_batch_id=1
    )

    assert result.run.state is SubmissionState.STOPPED
    assert repository.failures == [(1, False, TaskStatus.PAGE_CHANGED)]
    assert repository.failure_evidence == [None]


@pytest.mark.asyncio
async def test_input_stability_failure_persists_redacted_preclick_evidence() -> None:
    repository = FakeSubmissionRepository()
    safe_evidence = {
        "submit_clicked": False,
        "samples": [{"sha256": "0" * 64, "length": 0}],
    }
    worker = FakeWorker(
        {
            1: InputStabilityFailed(
                "edited title did not remain stable before submission",
                evidence=safe_evidence,
            )
        }
    )

    result = await _service(repository, worker).submit_canary(
        ScanTarget(1, 1), review_batch_id=1
    )

    assert result.run.state is SubmissionState.STOPPED
    assert repository.failures == [(1, False, TaskStatus.PAGE_CHANGED)]
    assert repository.failure_evidence == [{"preclick_input": safe_evidence}]


@pytest.mark.asyncio
async def test_canary_persists_contract_failure_evidence() -> None:
    repository = FakeSubmissionRepository()
    safe_evidence = {
        "reason_code": "unexpected_write",
        "method": "POST",
        "path": "/api/unknown/tail-write",
    }
    worker = FakeWorker(
        {
            1: SubmissionContractChanged(
                "contract changed",
                evidence=safe_evidence,
            )
        }
    )

    result = await _service(repository, worker).submit_canary(
        ScanTarget(1, 1), review_batch_id=1
    )

    assert result.run.state is SubmissionState.STOPPED_UNCERTAIN
    assert repository.failure_evidence == [{"contract_failure": safe_evidence}]


@pytest.mark.asyncio
async def test_run_single_diagnostic_executes_once_and_stops() -> None:
    repository = FakeSubmissionRepository()
    repository.run = replace(repository.run, total_count=1)
    repository.items = repository.items[:1]
    worker = FakeWorker({})

    result = await _service(repository, worker).run_single_diagnostic(1)

    assert worker.calls == [(1, "company-1")]
    assert repository.events == [
        ("claim", 1),
        ("draft_saved", 1),
        ("submission_started", 1),
        ("submitted", 1),
    ]
    assert repository.stop_calls == [1]
    assert repository.claim_next_calls == 0
    assert result.run.state is SubmissionState.STOPPED


@pytest.mark.asyncio
async def test_run_single_diagnostic_rejects_multi_item_canary() -> None:
    repository = FakeSubmissionRepository()
    worker = FakeWorker({})

    with pytest.raises(SubmissionConflict, match="Single-item diagnostic"):
        await _service(repository, worker).run_single_diagnostic(1)

    assert worker.calls == []
    assert repository.events == []
    assert repository.stop_calls == []


@pytest.mark.asyncio
async def test_three_item_pilot_runs_exactly_three_items_sequentially() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=3)
    worker = FakeWorker({})

    result = await _service(repository, worker).run_three_item_pilot(1)

    assert worker.calls == [(1, "company-1"), (2, "company-1"), (3, "company-1")]
    assert result.run.state is SubmissionState.COMPLETED
    assert len(result.items) == 3


@pytest.mark.asyncio
async def test_three_item_pilot_rejects_non_three_item_snapshot() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=4)

    with pytest.raises(SubmissionConflict, match="exactly three"):
        await _service(repository, FakeWorker({})).run_three_item_pilot(1)


@pytest.mark.asyncio
async def test_confirmed_batch_is_sequential_and_stops_on_first_error() -> None:
    repository = FakeSubmissionRepository()
    repository.run = replace(
        repository.run, state=SubmissionState.AWAITING_CANARY_CONFIRMATION
    )
    worker = FakeWorker({3: SubmissionResult.FAILED_UPDATE_ACK})

    result = await _service(repository, worker).confirm_and_continue(1, "马允杰")

    assert worker.calls == [(2, "company-1"), (3, "company-1")]
    assert repository.submitted == [2]
    assert repository.failures == [(3, True, TaskStatus.SUBMISSION_FAILED)]
    assert repository.claim_next_calls == 2
    assert result.run.state is SubmissionState.STOPPED_UNCERTAIN


@pytest.mark.asyncio
async def test_batch_continues_after_business_failure() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=3)
    worker = FakeWorker({1: InvalidTitle("rejected")})

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1, 2, 3]
    assert repository.failure_decisions[0] == (1, "InvalidTitle", True)
    assert result.run.state is SubmissionState.COMPLETED_WITH_FAILURES


@pytest.mark.asyncio
async def test_direct_submitter_preclick_timeout_allows_bounded_batch_to_continue() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=3)

    class TimeoutBeforeClickPage:
        def __init__(self) -> None:
            self.submit_clicks = 0

        async def goto(self, url: str, *, wait_until: str) -> None:
            assert "item-1" in url
            assert wait_until == "domcontentloaded"
            raise TimeoutError("edit page navigation timed out")

    page = TimeoutBeforeClickPage()
    succeeding_worker = FakeWorker({})
    factory_calls = 0

    def worker_factory(target: ScanTarget, hooks: SubmissionHooks):
        nonlocal factory_calls
        assert target == ScanTarget(1, 1)
        factory_calls += 1
        if factory_calls == 1:
            return RealTitleSubmitter(
                page=page,
                verify_company=lambda company_id: None,
            )
        succeeding_worker.hooks = hooks
        return succeeding_worker

    service = SubmissionService(
        repository=repository,  # type: ignore[arg-type]
        worker_factory=worker_factory,
        company_id_for_target=lambda target: "company-1",
        redact=lambda value: value,
    )

    result = await service.run_batch(1)

    assert page.submit_clicks == 0
    assert succeeding_worker.calls == [(2, "company-1"), (3, "company-1")]
    assert repository.failure_decisions == [(1, "PreclickPageChanged", True)]
    assert result.run.state is SubmissionState.COMPLETED_WITH_FAILURES


@pytest.mark.asyncio
async def test_batch_continues_after_proven_preclick_page_change() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=3)
    worker = FakeWorker({1: PreclickPageChanged("name input unavailable")})

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1, 2, 3]
    assert repository.failure_decisions == [(1, "PreclickPageChanged", True)]
    assert result.run.state is SubmissionState.COMPLETED_WITH_FAILURES


@pytest.mark.asyncio
async def test_post_click_page_change_is_uncertain_and_stops() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=3)
    worker = FakeWorker(
        {}, post_click_outcomes={1: PageChanged("acknowledgement changed")}
    )

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1]
    assert repository.failures == [(1, True, TaskStatus.SUBMISSION_FAILED)]
    assert repository.failure_decisions == [(1, "PageChanged", False)]
    assert result.run.state is SubmissionState.STOPPED_UNCERTAIN


@pytest.mark.asyncio
async def test_submission_rejected_is_uncertain_and_stops() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=3)
    worker = FakeWorker({1: SubmissionRejected("Ozon rejected the title")})

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1]
    assert repository.failures == [(1, True, TaskStatus.SUBMISSION_FAILED)]
    assert repository.failure_decisions == [(1, "SubmissionRejected", False)]
    assert result.run.state is SubmissionState.STOPPED_UNCERTAIN


@pytest.mark.asyncio
async def test_batch_stops_on_second_adjacent_safe_failure_of_same_type() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=5)
    worker = FakeWorker({1: InvalidTitle("bad"), 2: InvalidTitle("bad")})

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1, 2]
    assert [row[2] for row in repository.failure_decisions] == [True, False]
    assert result.run.state is SubmissionState.STOPPED


@pytest.mark.asyncio
async def test_success_resets_adjacent_safe_failure_fuse() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=3)
    worker = FakeWorker(
        {
            1: InvalidTitle("bad"),
            3: InvalidTitle("bad"),
        }
    )

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1, 2, 3]
    assert [row[2] for row in repository.failure_decisions] == [True, True]
    assert result.run.state is SubmissionState.COMPLETED_WITH_FAILURES


@pytest.mark.asyncio
async def test_different_safe_failure_type_resets_adjacent_failure_fuse() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=3)
    worker = FakeWorker(
        {
            1: InvalidTitle("bad"),
            2: ConcurrentEdit("title changed before submit"),
            3: InvalidTitle("bad"),
        }
    )

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1, 2, 3]
    assert [row[2] for row in repository.failure_decisions] == [True, True, True]
    assert result.run.state is SubmissionState.COMPLETED_WITH_FAILURES


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        CompanyMismatch("wrong company"),
        SubmissionContractChanged("contract changed"),
        ResponseContractMismatch("bad acknowledgement"),
        RealSubmissionOutcomeUnknown("remote state unknown", evidence={}),
        FatalSubmissionError("account retired"),
        TimeoutError("unknown failure"),
    ],
    ids=["company", "template", "response", "outcome", "account", "unknown"],
)
async def test_batch_stops_immediately_on_fatal_error(error: Exception) -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=4)
    worker = FakeWorker({1: error})

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1]
    assert repository.failure_decisions[0][2] is False
    assert result.run.state in {
        SubmissionState.STOPPED,
        SubmissionState.STOPPED_UNCERTAIN,
    }


@pytest.mark.asyncio
async def test_batch_persists_contract_failure_evidence_and_stops() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=4)
    safe_evidence = {
        "reason_code": "capture_count_mismatch",
        "path": "/api/v1/item/update",
        "expected_count": 1,
        "observed_count": 0,
    }
    worker = FakeWorker(
        {
            1: SubmissionContractChanged(
                "contract changed",
                evidence=safe_evidence,
            )
        }
    )

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1]
    assert repository.failure_evidence == [{"contract_failure": safe_evidence}]
    assert result.run.state is SubmissionState.STOPPED


@pytest.mark.asyncio
async def test_safe_preflight_error_stops_after_one_submit_attempt() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=1)
    worker = FakeWorker({1: SafePreflightTemporaryError("temporary")})

    result = await _service(repository, worker).run_batch(1)

    assert worker.calls == [(1, "company-1")]
    assert repository.failure_decisions == [
        (1, "SafePreflightTemporaryError", False)
    ]
    assert result.run.state is SubmissionState.STOPPED_UNCERTAIN
