import asyncio
from dataclasses import dataclass, replace
from datetime import UTC, datetime

import pytest

import ozon_repair.web.services as services_module
from ozon_repair.domain.models import (
    Account,
    AccountStatus,
    ScanTarget,
    Shop,
    TaskStatus,
)
from ozon_repair.orchestration.account_operations import (
    AccountOperationConflict,
    AccountOperationCoordinator,
)
from ozon_repair.repair.worker import SubmissionResult
from ozon_repair.repositories.submissions import SubmissionConflict
from ozon_repair.submissions.models import (
    SubmissionBatchPreview,
    SubmissionCandidate,
    SubmissionDiagnosticPreview,
    SubmissionItem,
    SubmissionItemState,
    SubmissionRun,
    SubmissionRunDetail,
    SubmissionState,
)
from ozon_repair.submissions.service import SubmissionHooks
from ozon_repair.web.services import FormalModeDisabled, LocalSubmissionService

CONCURRENCY_TIMEOUT_SECONDS = 1.0


class FakeControlPage:
    def __init__(self) -> None:
        self.url = "https://seller.ozon.ru/app/products/"
        self.goto_calls: list[tuple[str, str]] = []
        self.route_calls = 0
        self.unroute_calls = 0
        self.close_calls = 0

    async def goto(self, url: str, *, wait_until: str) -> None:
        self.url = url
        self.goto_calls.append((url, wait_until))

    async def has_visible_text(self, text: str) -> bool:
        return text == "商品列表"

    async def route(self, *args: object, **kwargs: object) -> None:
        self.route_calls += 1

    async def unroute(self, *args: object, **kwargs: object) -> None:
        self.unroute_calls += 1

    async def close(self) -> None:
        self.close_calls += 1


class FakeDedicatedPage:
    def __init__(
        self,
        *,
        close_error: Exception | None = None,
        close_release: asyncio.Event | None = None,
    ) -> None:
        self.close_error = close_error
        self.close_release = close_release
        self.close_started = asyncio.Event()
        self.close_calls = 0

    async def close(self) -> None:
        self.close_calls += 1
        self.close_started.set()
        if self.close_release is not None:
            await self.close_release.wait()
        if self.close_error is not None:
            raise self.close_error


class FakeSubmissionContext:
    def __init__(self, control_page: FakeControlPage) -> None:
        self.pages: list[object] = [control_page]
        self.new_pages: list[FakeDedicatedPage] = []
        self.new_page_called = asyncio.Event()
        self.new_page_started = asyncio.Event()
        self.new_page_release: asyncio.Event | None = None
        self.close_errors: list[Exception | None] = []
        self.close_releases: list[asyncio.Event | None] = []

    async def new_page(self) -> FakeDedicatedPage:
        self.new_page_started.set()
        if self.new_page_release is not None:
            await self.new_page_release.wait()
        close_error = self.close_errors.pop(0) if self.close_errors else None
        close_release = self.close_releases.pop(0) if self.close_releases else None
        page = FakeDedicatedPage(
            close_error=close_error,
            close_release=close_release,
        )
        self.new_pages.append(page)
        self.pages.append(page)
        self.new_page_called.set()
        return page


class FakeSubmissionSessions:
    def __init__(
        self,
        context: FakeSubmissionContext,
        *,
        close_error: Exception | None = None,
    ) -> None:
        self.context = context
        self.close_error = close_error
        self.activation_calls: list[int] = []
        self.close_calls: list[int] = []

    async def get_or_activate(self, *, account_id: int) -> FakeSubmissionContext:
        assert account_id == 1
        self.activation_calls.append(account_id)
        return self.context

    async def close(self, *, account_id: int) -> None:
        self.close_calls.append(account_id)
        if self.close_error is not None:
            raise self.close_error


class FakeSubmissionAccounts:
    def __init__(self) -> None:
        created_at = datetime(2026, 7, 17, tzinfo=UTC)
        self.account = Account(
            id=1,
            account_code="account-1",
            email_hint="hidden@example.test",
            user_data_dir="profiles/account-1",
            status=AccountStatus.AUTHENTICATED,
            enabled=True,
            created_at=created_at,
        )
        self.shop = Shop(9, 1, "company-1", "shop-1", True)

    def get_account(self, account_id: int) -> Account:
        assert account_id == 1
        return self.account

    def get_shop(self, shop_id: int) -> Shop:
        assert shop_id == 9
        return self.shop


class FakeCompanyObserver:
    def __init__(self) -> None:
        self.pages: list[object] = []

    async def observe(self, page: object) -> str:
        self.pages.append(page)
        return "company-1"


@dataclass
class WorkerGate:
    entered: asyncio.Event
    release: asyncio.Event


class FakeInnerWorker:
    def __init__(self, owner: "InnerWorkerFactory", **kwargs: object) -> None:
        self.owner = owner
        self.page = kwargs["page"]
        self.transport = kwargs.get("request_transport")
        self.verify_company = kwargs["verify_company"]
        self.on_submission_started = kwargs.get("on_submission_started")
        self.on_diagnostic_observed = kwargs.get("on_diagnostic_observed")
        self.offer_ids: list[str] = []

    async def submit(
        self,
        *,
        item_id: str,
        expected_old_name: str,
        new_name: str,
        company_id: str,
        offer_id: str,
    ) -> SubmissionResult:
        await self.verify_company(company_id)  # type: ignore[misc]
        self.offer_ids.append(offer_id)
        outcome = self.owner.outcomes.get(item_id)
        if isinstance(outcome, WorkerGate):
            outcome.entered.set()
            await outcome.release.wait()
        elif isinstance(outcome, BaseException):
            raise outcome
        return SubmissionResult.ACCEPTED


class InnerWorkerFactory:
    def __init__(self) -> None:
        self.instances: list[FakeInnerWorker] = []
        self.outcomes: dict[str, object] = {}

    def __call__(self, **kwargs: object) -> FakeInnerWorker:
        worker = FakeInnerWorker(self, **kwargs)
        self.instances.append(worker)
        return worker


class TransportFactory:
    def __init__(self) -> None:
        self.instances: list[object] = []
        self.pages: list[object] = []

    def __call__(self, page: object) -> object:
        transport = object()
        self.pages.append(page)
        self.instances.append(transport)
        return transport


async def _production_submission_service(
    monkeypatch: pytest.MonkeyPatch,
    *,
    repository: object | None = None,
    close_error: Exception | None = None,
    real_contract_diagnostic: bool = False,
) -> tuple[
    LocalSubmissionService,
    object,
    FakeControlPage,
    FakeSubmissionContext,
    FakeSubmissionSessions,
    FakeCompanyObserver,
    InnerWorkerFactory,
    TransportFactory,
]:
    control_page = FakeControlPage()
    context = FakeSubmissionContext(control_page)
    sessions = FakeSubmissionSessions(context, close_error=close_error)
    observer = FakeCompanyObserver()
    workers = InnerWorkerFactory()
    transports = TransportFactory()
    monkeypatch.setattr(services_module, "RepairWorker", workers, raising=False)
    monkeypatch.setattr(services_module, "RealTitleSubmitter", workers)
    monkeypatch.setattr(
        services_module,
        "BrowserRequestTransport",
        transports,
        raising=False,
    )
    local = LocalSubmissionService(
        repository=repository or object(),  # type: ignore[arg-type]
        accounts=FakeSubmissionAccounts(),  # type: ignore[arg-type]
        sessions=sessions,  # type: ignore[arg-type]
        observer=observer,
        real_contract_diagnostic=real_contract_diagnostic,
    )
    core = await local._service_for(ScanTarget(1, 9))
    return (
        local,
        core,
        control_page,
        context,
        sessions,
        observer,
        workers,
        transports,
    )


def _hooks() -> SubmissionHooks:
    return SubmissionHooks(
        draft_saved=lambda evidence: None,
        submission_started=lambda evidence: None,
        diagnostic_observed=lambda evidence: None,
    )


@pytest.mark.asyncio
async def test_diagnostic_mode_uses_direct_submitter_without_request_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, core, _, _, _, _, workers, transports = await _production_submission_service(
        monkeypatch,
        real_contract_diagnostic=True,
    )
    worker = core._worker_factory(ScanTarget(1, 9), _hooks())  # type: ignore[attr-defined]

    result = await worker.submit(
        item_id="item-1",
        offer_id="offer-1",
        expected_old_name="Old",
        new_name="New",
        company_id="company-1",
    )

    assert result is SubmissionResult.ACCEPTED
    assert len(workers.instances) == 1
    assert workers.instances[0].offer_ids == ["offer-1"]
    assert transports.instances == []


@pytest.mark.asyncio
async def test_formal_mode_uses_direct_submitter_from_managed_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    control_page = FakeControlPage()
    context = FakeSubmissionContext(control_page)
    sessions = FakeSubmissionSessions(context)
    observer = FakeCompanyObserver()
    submitters = InnerWorkerFactory()

    def forbidden_constructor(*args: object, **kwargs: object) -> object:
        raise AssertionError("legacy submission construction is forbidden in formal mode")

    monkeypatch.setattr(
        services_module,
        "RepairWorker",
        forbidden_constructor,
        raising=False,
    )
    monkeypatch.setattr(
        services_module,
        "BrowserRequestTransport",
        forbidden_constructor,
        raising=False,
    )
    monkeypatch.setattr(services_module, "RealTitleSubmitter", submitters)
    local = LocalSubmissionService(
        repository=object(),  # type: ignore[arg-type]
        accounts=FakeSubmissionAccounts(),  # type: ignore[arg-type]
        sessions=sessions,  # type: ignore[arg-type]
        observer=observer,
    )
    core = await local._service_for(ScanTarget(1, 9))
    hooks = _hooks()
    worker = core._worker_factory(ScanTarget(1, 9), hooks)  # type: ignore[attr-defined]

    result = await worker.submit(
        item_id="item-1",
        offer_id="offer-1",
        expected_old_name="Old",
        new_name="New",
        company_id="company-1",
    )

    assert result is SubmissionResult.ACCEPTED
    assert sessions.activation_calls == [1]
    assert len(submitters.instances) == 1
    submitter = submitters.instances[0]
    assert submitter.page is context.new_pages[0]
    assert submitter.on_submission_started is hooks.submission_started
    assert submitter.on_diagnostic_observed is hooks.diagnostic_observed
    assert submitter.offer_ids == ["offer-1"]


@pytest.mark.asyncio
async def test_diagnostic_mode_refuses_confirm_and_continue_before_repository_access() -> None:
    local = LocalSubmissionService(
        repository=object(),  # type: ignore[arg-type]
        accounts=FakeSubmissionAccounts(),  # type: ignore[arg-type]
        real_contract_diagnostic=True,
    )

    with pytest.raises(FormalModeDisabled, match="never continues"):
        await local.confirm_and_continue(15, "马允杰")


def _retirement_item(task_id: int, position: int) -> SubmissionItem:
    return SubmissionItem(
        run_id=7,
        task_id=task_id,
        position=position,
        item_id=f"item-{task_id}",
        offer_id=f"offer-{task_id}",
        original_name="Old",
        proposed_name="New",
        state=SubmissionItemState.PROCESSING,
        update_ack=None,
        draft_ack=None,
        started_at=None,
        finished_at=None,
        error_type=None,
        error_message=None,
    )


class RetirementRepository:
    def __init__(self) -> None:
        self.run = replace(
            _detail().run,
            shop_id=9,
            total_count=2,
            canary_task_id=1,
        )
        self.items = [_retirement_item(2, 2), _retirement_item(3, 3)]
        self.claim_next_calls = 0
        self.failures: list[tuple[int, bool, str]] = []

    def get(self, run_id: int) -> SubmissionRunDetail:
        assert run_id == 7
        return SubmissionRunDetail(self.run, tuple(self.items))

    def confirm_canary(self, run_id: int, reviewer_name: str) -> SubmissionRun:
        assert run_id == 7 and reviewer_name == "Reviewer"
        self.run = replace(self.run, state=SubmissionState.RUNNING)
        return self.run

    def claim_next(self, run_id: int) -> SubmissionItem | None:
        assert run_id == 7
        self.claim_next_calls += 1
        if self.claim_next_calls > len(self.items):
            return None
        return self.items[self.claim_next_calls - 1]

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
    ) -> SubmissionRun:
        assert run_id == 7
        assert task_status is TaskStatus.SUBMISSION_FAILED
        assert error_message
        assert update_ack is None and draft_ack is None
        self.failures.append((task_id, uncertain, error_type))
        self.run = replace(
            self.run,
            state=(
                SubmissionState.STOPPED_UNCERTAIN
                if uncertain
                else SubmissionState.STOPPED
            ),
        )
        return self.run

    def record_draft_saved(
        self, run_id: int, task_id: int, evidence: dict[str, object]
    ) -> None:
        raise AssertionError("cleanup fault happens before a draft checkpoint")

    def record_submission_started(
        self, run_id: int, task_id: int, evidence: dict[str, object]
    ) -> None:
        raise AssertionError("cleanup fault happens before a submission checkpoint")

    def record_submitted(self, run_id: int, task_id: int) -> SubmissionRun:
        raise AssertionError("retired account item must not be recorded submitted")


class SuccessfulBatchRepository(RetirementRepository):
    def __init__(self) -> None:
        super().__init__()
        self.submitted: list[int] = []

    def record_submitted(self, run_id: int, task_id: int) -> SubmissionRun:
        assert run_id == 7
        self.submitted.append(task_id)
        self.run = replace(
            self.run,
            state=(
                SubmissionState.COMPLETED
                if len(self.submitted) == len(self.items)
                else SubmissionState.RUNNING
            ),
        )
        return self.run

    def record_failure(
        self,
        run_id: int,
        task_id: int,
        **kwargs: object,
    ) -> SubmissionRun:
        raise AssertionError("successful batch must not record a failure")


class SuccessfulThreeItemPilotRepository(SuccessfulBatchRepository):
    def __init__(self) -> None:
        super().__init__()
        self.run = replace(
            self.run,
            state=SubmissionState.RUNNING,
            total_count=3,
            canary_task_id=None,
            confirmed_by="马允杰",
            candidate_digest="a" * 64,
        )
        self.items = [
            _retirement_item(task_id, task_id) for task_id in range(1, 4)
        ]

    def create_three_item_pilot(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        reviewer_name: str,
        expected_selection_digest: str,
    ) -> SubmissionRun:
        assert target == ScanTarget(1, 9)
        assert review_batch_id == 1
        assert reviewer_name == "马允杰"
        assert expected_selection_digest == "a" * 64
        return self.run


def _detail(
    state: SubmissionState = SubmissionState.AWAITING_CANARY_CONFIRMATION,
    *,
    account_id: int = 1,
    shop_id: int = 1,
) -> SubmissionRunDetail:
    now = datetime(2026, 7, 15, tzinfo=UTC)
    return SubmissionRunDetail(
        SubmissionRun(
            id=7,
            review_batch_id=1,
            account_id=account_id,
            shop_id=shop_id,
            candidate_digest="digest",
            state=state,
            total_count=1,
            canary_task_id=1,
            stop_requested=state is SubmissionState.STOPPED,
            confirmed_by=None,
            created_at=now,
            updated_at=now,
            canary_confirmed_at=None,
            completed_at=now if state is SubmissionState.STOPPED else None,
            last_error_type=None,
            last_error_message=None,
        ),
        (),
    )


@dataclass
class StoppedRepository:
    def get(self, run_id: int) -> SubmissionRunDetail:
        return _detail(SubmissionState.STOPPED)


class ForbiddenAccounts:
    def get_account(self, account_id: int) -> None:
        raise AssertionError("invalid run must stop before account access")

    def get_shop(self, shop_id: int) -> None:
        raise AssertionError("invalid run must stop before shop access")


class GatedCore:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.error = error

    async def submit_canary(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionRunDetail:
        self.entered.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error
        return _detail(account_id=target.account_id, shop_id=target.shop_id)

    async def confirm_and_continue(
        self, run_id: int, reviewer_name: str
    ) -> SubmissionRunDetail:
        raise AssertionError("confirmation core is not expected in these tests")


class CoreFactory:
    def __init__(self, *cores: GatedCore) -> None:
        self.cores = cores
        self.targets: list[ScanTarget] = []
        self.unexpected_access = asyncio.Event()

    async def __call__(self, target: ScanTarget) -> GatedCore:
        self.targets.append(target)
        index = len(self.targets) - 1
        if index >= len(self.cores):
            self.unexpected_access.set()
            raise AssertionError("browser service was accessed unexpectedly")
        return self.cores[index]


class MutableRepository:
    def __init__(self, detail: SubmissionRunDetail) -> None:
        self.detail = detail
        self.get_calls = 0
        self.first_read = asyncio.Event()

    def get(self, run_id: int) -> SubmissionRunDetail:
        self.get_calls += 1
        self.first_read.set()
        return self.detail


class BoundedReservationRepository:
    def __init__(self, *, create_error: Exception | None = None) -> None:
        self.create_error = create_error
        self.create_calls: list[tuple[ScanTarget, int, int, str, str]] = []
        self.stop_calls = 0
        detail = _detail(SubmissionState.RUNNING, account_id=1, shop_id=1)
        self.detail = SubmissionRunDetail(
            replace(
                detail.run,
                canary_task_id=None,
                confirmed_by="马允杰",
                candidate_digest="a" * 64,
            ),
            detail.items,
        )

    def create_batch(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        limit: int,
        reviewer_name: str,
        expected_selection_digest: str,
    ) -> SubmissionRun:
        self.create_calls.append(
            (
                target,
                review_batch_id,
                limit,
                reviewer_name,
                expected_selection_digest,
            )
        )
        if self.create_error is not None:
            raise self.create_error
        return self.detail.run

    def get(self, run_id: int) -> SubmissionRunDetail:
        assert run_id == 7
        return self.detail

    def request_stop(self, run_id: int) -> None:
        assert run_id == 7
        self.stop_calls += 1


class CompletedBoundedCore:
    def __init__(self) -> None:
        self.run_ids: list[int] = []

    async def run_batch(self, run_id: int) -> SubmissionRunDetail:
        self.run_ids.append(run_id)
        return _detail(SubmissionState.COMPLETED, account_id=1, shop_id=1)


class DiagnosticReservationRepository:
    def __init__(self, *, create_error: Exception | None = None) -> None:
        self.create_error = create_error
        self.preview_calls: list[tuple[ScanTarget, int]] = []
        self.create_calls: list[tuple[ScanTarget, int, int, str, str]] = []
        self.stop_calls: list[int] = []
        self.detail = _detail(
            SubmissionState.CANARY_RUNNING,
            account_id=1,
            shop_id=1,
        )

    def preview_single_diagnostic(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionDiagnosticPreview:
        self.preview_calls.append((target, review_batch_id))
        return SubmissionDiagnosticPreview(
            account_id=1,
            shop_id=1,
            review_batch_id=1,
            approved_digest="b" * 64,
            selection_digest="a" * 64,
            candidate=SubmissionCandidate(1, 4, "5481489522", "offer-4", "Old", "New"),
        )

    def create_single_diagnostic(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        expected_task_id: int,
        expected_item_id: str,
        expected_selection_digest: str,
    ) -> SubmissionRun:
        self.create_calls.append(
            (
                target,
                review_batch_id,
                expected_task_id,
                expected_item_id,
                expected_selection_digest,
            )
        )
        if self.create_error is not None:
            raise self.create_error
        return self.detail.run

    def get(self, run_id: int) -> SubmissionRunDetail:
        assert run_id == 7
        return self.detail

    def request_stop(self, run_id: int) -> None:
        assert run_id == 7
        self.stop_calls.append(run_id)


class CompletedDiagnosticCore:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.run_ids: list[int] = []

    async def run_single_diagnostic(self, run_id: int) -> SubmissionRunDetail:
        self.run_ids.append(run_id)
        if self.error is not None:
            raise self.error
        return _detail(SubmissionState.STOPPED, account_id=1, shop_id=1)


class ThreeItemPilotReservationRepository:
    def __init__(self) -> None:
        self.preview_calls: list[tuple[ScanTarget, int]] = []
        self.create_calls: list[tuple[ScanTarget, int, str, str]] = []
        self.stop_calls: list[int] = []
        detail = _detail(SubmissionState.RUNNING, account_id=1, shop_id=1)
        self.detail = SubmissionRunDetail(
            replace(
                detail.run,
                total_count=3,
                canary_task_id=None,
                confirmed_by="马允杰",
                candidate_digest="a" * 64,
            ),
            detail.items,
        )

    def preview_three_item_pilot(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionBatchPreview:
        self.preview_calls.append((target, review_batch_id))
        return SubmissionBatchPreview(
            account_id=1,
            shop_id=1,
            review_batch_id=1,
            limit=3,
            approved_digest="b" * 64,
            selection_digest="a" * 64,
            items=tuple(
                SubmissionCandidate(
                    position,
                    position,
                    f"item-{position}",
                    f"offer-{position}",
                    f"Old {position}",
                    f"New {position}",
                )
                for position in range(1, 4)
            ),
        )

    def create_three_item_pilot(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        reviewer_name: str,
        expected_selection_digest: str,
    ) -> SubmissionRun:
        self.create_calls.append(
            (target, review_batch_id, reviewer_name, expected_selection_digest)
        )
        return self.detail.run

    def get(self, run_id: int) -> SubmissionRunDetail:
        assert run_id == 7
        return self.detail

    def request_stop(self, run_id: int) -> None:
        assert run_id == 7
        self.stop_calls.append(run_id)


class CompletedThreeItemPilotCore:
    def __init__(self) -> None:
        self.run_ids: list[int] = []

    async def run_three_item_pilot(self, run_id: int) -> SubmissionRunDetail:
        self.run_ids.append(run_id)
        detail = _detail(SubmissionState.COMPLETED, account_id=1, shop_id=1)
        return SubmissionRunDetail(
            replace(detail.run, total_count=3, canary_task_id=None),
            detail.items,
        )


def test_three_item_pilot_preview_requires_diagnostic_mode() -> None:
    repository = ThreeItemPilotReservationRepository()
    service = LocalSubmissionService(
        repository=repository,  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
    )

    with pytest.raises(FormalModeDisabled, match="three-item pilot"):
        service.preview_three_item_pilot(ScanTarget(1, 1), 1)

    assert repository.preview_calls == []


@pytest.mark.asyncio
async def test_three_item_pilot_reservation_runs_and_releases_account() -> None:
    repository = ThreeItemPilotReservationRepository()
    coordinator = AccountOperationCoordinator()
    service = LocalSubmissionService(
        repository=repository,  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
        coordinator=coordinator,
        real_contract_diagnostic=True,
    )
    core = CompletedThreeItemPilotCore()

    async def service_for(target: ScanTarget) -> CompletedThreeItemPilotCore:
        assert target == ScanTarget(1, 1)
        return core

    service._service_for = service_for  # type: ignore[method-assign]
    preview = service.preview_three_item_pilot(ScanTarget(1, 1), 1)
    reservation = service.reserve_three_item_pilot(
        ScanTarget(1, 1),
        1,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )
    with pytest.raises(AccountOperationConflict):
        coordinator.acquire(1)

    result = await reservation.execute()

    assert result.run.total_count == 3
    assert core.run_ids == [7]
    assert repository.stop_calls == []
    replacement = coordinator.acquire(1)
    replacement.release()


def test_single_diagnostic_preview_requires_diagnostic_mode() -> None:
    repository = DiagnosticReservationRepository()
    service = LocalSubmissionService(
        repository=repository,  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
    )

    with pytest.raises(FormalModeDisabled, match="diagnostic mode"):
        service.preview_single_diagnostic(ScanTarget(1, 1), 1)

    assert repository.preview_calls == []


@pytest.mark.asyncio
async def test_single_diagnostic_reservation_runs_once_and_releases_account() -> None:
    repository = DiagnosticReservationRepository()
    coordinator = AccountOperationCoordinator()
    service = LocalSubmissionService(
        repository=repository,  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
        coordinator=coordinator,
        real_contract_diagnostic=True,
    )
    core = CompletedDiagnosticCore()

    async def service_for(target: ScanTarget) -> CompletedDiagnosticCore:
        assert target == ScanTarget(1, 1)
        return core

    service._service_for = service_for  # type: ignore[method-assign]
    preview = service.preview_single_diagnostic(ScanTarget(1, 1), 1)
    reservation = service.reserve_single_diagnostic(
        ScanTarget(1, 1),
        1,
        expected_task_id=preview.candidate.task_id,
        expected_item_id=preview.candidate.item_id,
        expected_selection_digest=preview.selection_digest,
    )
    with pytest.raises(AccountOperationConflict):
        coordinator.acquire(1)

    result = await reservation.execute()

    assert result.run.state is SubmissionState.STOPPED
    assert core.run_ids == [7]
    assert repository.stop_calls == []
    replacement = coordinator.acquire(1)
    replacement.release()


@pytest.mark.asyncio
async def test_single_diagnostic_reservation_failure_stops_and_releases() -> None:
    repository = DiagnosticReservationRepository()
    coordinator = AccountOperationCoordinator()
    service = LocalSubmissionService(
        repository=repository,  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
        coordinator=coordinator,
        real_contract_diagnostic=True,
    )
    core = CompletedDiagnosticCore(error=RuntimeError("boom"))

    async def service_for(target: ScanTarget) -> CompletedDiagnosticCore:
        return core

    service._service_for = service_for  # type: ignore[method-assign]
    reservation = service.reserve_single_diagnostic(
        ScanTarget(1, 1),
        1,
        expected_task_id=4,
        expected_item_id="5481489522",
        expected_selection_digest="a" * 64,
    )

    with pytest.raises(RuntimeError, match="boom"):
        await reservation.execute()

    assert repository.stop_calls == [7]
    replacement = coordinator.acquire(1)
    replacement.release()


def test_single_diagnostic_creation_failure_releases_account() -> None:
    repository = DiagnosticReservationRepository(
        create_error=SubmissionConflict("selection changed")
    )
    coordinator = AccountOperationCoordinator()
    service = LocalSubmissionService(
        repository=repository,  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
        coordinator=coordinator,
        real_contract_diagnostic=True,
    )

    with pytest.raises(SubmissionConflict, match="selection changed"):
        service.reserve_single_diagnostic(
            ScanTarget(1, 1),
            1,
            expected_task_id=4,
            expected_item_id="5481489522",
            expected_selection_digest="a" * 64,
        )

    replacement = coordinator.acquire(1)
    replacement.release()


def test_unused_single_diagnostic_reservation_stops_run() -> None:
    repository = DiagnosticReservationRepository()
    coordinator = AccountOperationCoordinator()
    service = LocalSubmissionService(
        repository=repository,  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
        coordinator=coordinator,
        real_contract_diagnostic=True,
    )
    reservation = service.reserve_single_diagnostic(
        ScanTarget(1, 1),
        1,
        expected_task_id=4,
        expected_item_id="5481489522",
        expected_selection_digest="a" * 64,
    )

    reservation.release()

    assert repository.stop_calls == [7]
    replacement = coordinator.acquire(1)
    replacement.release()


@pytest.mark.asyncio
async def test_batch_reservation_holds_then_releases_account_without_stopping_success() -> None:
    repository = BoundedReservationRepository()
    coordinator = AccountOperationCoordinator()
    service = LocalSubmissionService(
        repository=repository,  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
        coordinator=coordinator,
    )
    core = CompletedBoundedCore()

    async def service_for(target: ScanTarget) -> CompletedBoundedCore:
        assert target == ScanTarget(1, 1)
        return core

    service._service_for = service_for  # type: ignore[method-assign]

    reservation = service.reserve_batch(
        ScanTarget(1, 1),
        1,
        limit=10,
        reviewer_name="马允杰",
        expected_selection_digest="a" * 64,
    )
    with pytest.raises(AccountOperationConflict):
        coordinator.acquire(1)

    result = await reservation.execute()
    reservation.release()

    assert result.run.state is SubmissionState.COMPLETED
    assert core.run_ids == [7]
    assert repository.stop_calls == 0
    replacement = coordinator.acquire(1)
    replacement.release()


def test_batch_reservation_releases_account_when_run_creation_fails() -> None:
    repository = BoundedReservationRepository(
        create_error=SubmissionConflict("selection changed")
    )
    coordinator = AccountOperationCoordinator()
    service = LocalSubmissionService(
        repository=repository,  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
        coordinator=coordinator,
    )

    with pytest.raises(SubmissionConflict, match="selection changed"):
        service.reserve_batch(
            ScanTarget(1, 1),
            1,
            limit=10,
            reviewer_name="马允杰",
            expected_selection_digest="a" * 64,
        )

    replacement = coordinator.acquire(1)
    replacement.release()


def _local_service(
    factory: CoreFactory,
    repository: object | None = None,
) -> LocalSubmissionService:
    service = LocalSubmissionService(
        repository=repository or object(),  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
    )
    service._service_for = factory  # type: ignore[method-assign]
    return service


async def _cancel_pending(
    tasks: list[asyncio.Task[SubmissionRunDetail]],
) -> None:
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_invalid_confirmation_stops_before_browser_or_account_access() -> None:
    service = LocalSubmissionService(
        repository=StoppedRepository(),  # type: ignore[arg-type]
        accounts=ForbiddenAccounts(),  # type: ignore[arg-type]
    )

    with pytest.raises(SubmissionConflict, match="not awaiting"):
        await service.confirm_and_continue(7, "Reviewer")


@pytest.mark.asyncio
async def test_same_account_submissions_do_not_overlap() -> None:
    first_core = GatedCore()
    second_core = GatedCore()
    factory = CoreFactory(first_core, second_core)
    service = _local_service(factory)
    first_target = ScanTarget(1, 11)
    second_target = ScanTarget(1, 12)
    tasks: list[asyncio.Task[SubmissionRunDetail]] = []

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            first = asyncio.create_task(service.submit_canary(first_target, 1))
            tasks.append(first)
            await first_core.entered.wait()

            with pytest.raises(AccountOperationConflict):
                await service.submit_canary(second_target, 2)

            first_core.release.set()
            await first
            second = asyncio.create_task(service.submit_canary(second_target, 2))
            tasks.append(second)
            await second_core.entered.wait()
            second_core.release.set()
            await second
            assert factory.targets == [first_target, second_target]
    finally:
        await _cancel_pending(tasks)


@pytest.mark.asyncio
async def test_different_account_submissions_can_overlap() -> None:
    first_core = GatedCore()
    second_core = GatedCore()
    factory = CoreFactory(first_core, second_core)
    service = _local_service(factory)
    tasks: list[asyncio.Task[SubmissionRunDetail]] = []

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            first = asyncio.create_task(service.submit_canary(ScanTarget(1, 11), 1))
            second = asyncio.create_task(service.submit_canary(ScanTarget(2, 21), 2))
            tasks.extend((first, second))

            await first_core.entered.wait()
            await second_core.entered.wait()
            assert factory.targets == [ScanTarget(1, 11), ScanTarget(2, 21)]

            first_core.release.set()
            second_core.release.set()
            await asyncio.gather(first, second)
    finally:
        await _cancel_pending(tasks)


@pytest.mark.asyncio
async def test_submission_exception_releases_account_lock() -> None:
    first_core = GatedCore(error=RuntimeError("boom"))
    second_core = GatedCore()
    factory = CoreFactory(first_core, second_core)
    service = _local_service(factory)
    tasks: list[asyncio.Task[SubmissionRunDetail]] = []

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            first = asyncio.create_task(service.submit_canary(ScanTarget(1, 11), 1))
            tasks.append(first)
            await first_core.entered.wait()

            with pytest.raises(AccountOperationConflict):
                await service.submit_canary(ScanTarget(1, 12), 2)

            first_core.release.set()
            with pytest.raises(RuntimeError, match="boom"):
                await first
            second = asyncio.create_task(
                service.submit_canary(ScanTarget(1, 12), 2)
            )
            tasks.append(second)
            await second_core.entered.wait()
            second_core.release.set()
            await second
            assert factory.targets == [ScanTarget(1, 11), ScanTarget(1, 12)]
    finally:
        await _cancel_pending(tasks)


@pytest.mark.asyncio
async def test_submission_cancellation_releases_account_lock() -> None:
    first_core = GatedCore()
    second_core = GatedCore()
    factory = CoreFactory(first_core, second_core)
    service = _local_service(factory)
    tasks: list[asyncio.Task[SubmissionRunDetail]] = []

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            first = asyncio.create_task(service.submit_canary(ScanTarget(1, 11), 1))
            tasks.append(first)
            await first_core.entered.wait()

            with pytest.raises(AccountOperationConflict):
                await service.submit_canary(ScanTarget(1, 12), 2)

            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(
                service.submit_canary(ScanTarget(1, 12), 2)
            )
            tasks.append(second)
            await second_core.entered.wait()
            second_core.release.set()
            await second
            assert factory.targets == [ScanTarget(1, 11), ScanTarget(1, 12)]
    finally:
        await _cancel_pending(tasks)


@pytest.mark.asyncio
async def test_active_canary_rejects_confirmation_before_browser_access() -> None:
    repository = MutableRepository(_detail())
    canary_core = GatedCore()
    factory = CoreFactory(canary_core)
    service = _local_service(factory, repository)
    tasks: list[asyncio.Task[SubmissionRunDetail]] = []

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            canary = asyncio.create_task(
                service.submit_canary(ScanTarget(1, 11), 1)
            )
            tasks.append(canary)
            await canary_core.entered.wait()
            with pytest.raises(AccountOperationConflict):
                await service.confirm_and_continue(7, "Reviewer")

            canary_core.release.set()
            await canary

            assert repository.get_calls == 1
            assert factory.targets == [ScanTarget(1, 11)]
            assert not factory.unexpected_access.is_set()
    finally:
        await _cancel_pending(tasks)


@pytest.mark.asyncio
async def test_each_item_owns_a_distinct_page_and_direct_submitter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        _,
        core,
        control_page,
        context,
        sessions,
        observer,
        workers,
        transports,
    ) = await _production_submission_service(monkeypatch)
    target = ScanTarget(1, 9)

    first = core._worker_factory(target, _hooks())  # type: ignore[attr-defined]
    second = core._worker_factory(target, _hooks())  # type: ignore[attr-defined]
    for worker, item_id in ((first, "item-1"), (second, "item-2")):
        assert (
            await worker.submit(
                item_id=item_id,
                expected_old_name="Old",
                new_name="New",
                company_id="company-1",
            )
            is SubmissionResult.ACCEPTED
        )

    assert len(context.new_pages) == 2
    assert context.new_pages[0] is not context.new_pages[1]
    assert transports.instances == []
    assert [worker.page for worker in workers.instances] == context.new_pages
    assert [worker.transport for worker in workers.instances] == [None, None]
    assert [page.close_calls for page in context.new_pages] == [1, 1]
    assert control_page.route_calls == 0
    assert control_page.unroute_calls == 0
    assert control_page.close_calls == 0
    assert observer.pages == [control_page, control_page, control_page]
    assert sessions.close_calls == []


@pytest.mark.asyncio
async def test_confirmed_batch_public_path_owns_distinct_pages_and_direct_submitters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = SuccessfulBatchRepository()
    (
        local,
        _,
        control_page,
        context,
        sessions,
        observer,
        workers,
        transports,
    ) = await _production_submission_service(
        monkeypatch,
        repository=repository,
    )

    result = await local.confirm_and_continue(7, "Reviewer")

    assert result.run.state is SubmissionState.COMPLETED
    assert repository.claim_next_calls == 2
    assert repository.submitted == [2, 3]
    assert len(context.new_pages) == 2
    assert context.new_pages[0] is not context.new_pages[1]
    assert transports.instances == []
    assert [worker.page for worker in workers.instances] == context.new_pages
    assert [worker.transport for worker in workers.instances] == [None, None]
    assert [page.close_calls for page in context.new_pages] == [1, 1]
    assert control_page.route_calls == 0
    assert control_page.unroute_calls == 0
    assert control_page.close_calls == 0
    assert all(page is control_page for page in observer.pages)
    assert sessions.close_calls == []


@pytest.mark.asyncio
async def test_three_item_pilot_uses_distinct_pages_and_direct_submitters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = SuccessfulThreeItemPilotRepository()
    (
        local,
        _,
        control_page,
        context,
        sessions,
        observer,
        workers,
        transports,
    ) = await _production_submission_service(
        monkeypatch,
        repository=repository,
        real_contract_diagnostic=True,
    )
    reservation = local.reserve_three_item_pilot(
        ScanTarget(1, 9),
        1,
        reviewer_name="马允杰",
        expected_selection_digest="a" * 64,
    )

    result = await reservation.execute()

    assert result.run.state is SubmissionState.COMPLETED
    assert repository.submitted == [1, 2, 3]
    assert repository.claim_next_calls == 3
    assert len(context.new_pages) == 3
    assert len({id(page) for page in context.new_pages}) == 3
    assert [worker.page for worker in workers.instances] == context.new_pages
    assert transports.instances == []
    assert [page.close_calls for page in context.new_pages] == [1, 1, 1]
    assert control_page.close_calls == 0
    assert all(page is control_page for page in observer.pages)
    assert sessions.close_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [RuntimeError("worker failed"), TimeoutError("worker timed out")],
    ids=["ordinary-failure", "timeout"],
)
async def test_dedicated_page_closes_after_worker_failure(
    monkeypatch: pytest.MonkeyPatch,
    outcome: Exception,
) -> None:
    _, core, _, context, sessions, _, workers, _ = (
        await _production_submission_service(monkeypatch)
    )
    workers.outcomes["item-fail"] = outcome
    worker = core._worker_factory(ScanTarget(1, 9), _hooks())  # type: ignore[attr-defined]

    with pytest.raises(type(outcome), match=str(outcome)):
        await worker.submit(
            item_id="item-fail",
            expected_old_name="Old",
            new_name="New",
            company_id="company-1",
        )

    assert len(context.new_pages) == 1
    assert context.new_pages[0].close_calls == 1
    assert sessions.close_calls == []


@pytest.mark.asyncio
async def test_dedicated_page_closes_after_worker_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, core, _, context, sessions, _, workers, _ = (
        await _production_submission_service(monkeypatch)
    )
    gate = WorkerGate(asyncio.Event(), asyncio.Event())
    workers.outcomes["item-cancel"] = gate
    worker = core._worker_factory(ScanTarget(1, 9), _hooks())  # type: ignore[attr-defined]
    task = asyncio.create_task(
        worker.submit(
            item_id="item-cancel",
            expected_old_name="Old",
            new_name="New",
            company_id="company-1",
        )
    )

    await gate.entered.wait()
    task.cancel("cancel-body")
    with pytest.raises(asyncio.CancelledError, match="cancel-body"):
        await task

    assert len(context.new_pages) == 1
    assert context.new_pages[0].close_calls == 1
    assert sessions.close_calls == []


@pytest.mark.asyncio
async def test_repeated_cancellation_waits_for_cleanup_and_preserves_first_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, core, _, context, _, _, _, _ = await _production_submission_service(
        monkeypatch
    )
    close_release = asyncio.Event()
    context.close_releases.append(close_release)
    worker = core._worker_factory(ScanTarget(1, 9), _hooks())  # type: ignore[attr-defined]
    loop = asyncio.get_running_loop()
    loop_errors: list[dict[str, object]] = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, details: loop_errors.append(details))
    task = asyncio.create_task(
        worker.submit(
            item_id="item-cancel-cleanup",
            expected_old_name="Old",
            new_name="New",
            company_id="company-1",
        )
    )

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            await context.new_page_called.wait()
            page = context.new_pages[0]
            await page.close_started.wait()
            task.cancel("first-cancel")
            await asyncio.sleep(0)
            task.cancel("second-cancel")
            await asyncio.sleep(0)
            assert not task.done()
            close_release.set()
            with pytest.raises(asyncio.CancelledError) as cancelled:
                await task
            assert cancelled.value.args == ("first-cancel",)
            await asyncio.sleep(0)
            assert page.close_calls == 1
            assert loop_errors == []
    finally:
        close_release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        loop.set_exception_handler(previous_handler)


@pytest.mark.asyncio
async def test_cancellation_during_new_page_still_closes_created_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, core, control_page, context, sessions, _, workers, transports = (
        await _production_submission_service(monkeypatch)
    )
    new_page_release = asyncio.Event()
    context.new_page_release = new_page_release
    worker = core._worker_factory(ScanTarget(1, 9), _hooks())  # type: ignore[attr-defined]
    task = asyncio.create_task(
        worker.submit(
            item_id="item-cancel-new-page",
            expected_old_name="Old",
            new_name="New",
            company_id="company-1",
        )
    )

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            await context.new_page_started.wait()
            task.cancel("first-new-page-cancel")
            await asyncio.sleep(0)
            task.cancel("second-new-page-cancel")
            await asyncio.sleep(0)
            assert not task.done()
            new_page_release.set()
            with pytest.raises(asyncio.CancelledError) as cancelled:
                await task
            assert cancelled.value.args == ("first-new-page-cancel",)
    finally:
        new_page_release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert len(context.new_pages) == 1
    assert context.new_pages[0].close_calls == 1
    assert workers.instances == []
    assert transports.instances == []
    assert sessions.close_calls == []
    assert control_page.route_calls == 0
    assert control_page.unroute_calls == 0
    assert control_page.close_calls == 0


@pytest.mark.asyncio
async def test_page_close_failure_retires_account_and_surfaces_safe_fault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, core, _, context, sessions, _, _, _ = await _production_submission_service(
        monkeypatch
    )
    context.close_errors.append(RuntimeError("page close failed"))
    worker = core._worker_factory(ScanTarget(1, 9), _hooks())  # type: ignore[attr-defined]

    with pytest.raises(RuntimeError, match="dedicated submission page"):
        await worker.submit(
            item_id="item-close-fail",
            expected_old_name="Old",
            new_name="New",
            company_id="company-1",
        )

    assert sessions.close_calls == [1]


@pytest.mark.asyncio
async def test_inner_error_outranks_page_and_retirement_cleanup_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, core, _, context, sessions, _, workers, _ = (
        await _production_submission_service(
            monkeypatch,
            close_error=RuntimeError("manager close failed"),
        )
    )
    workers.outcomes["item-priority"] = ValueError("inner failed")
    context.close_errors.append(RuntimeError("page close failed"))
    worker = core._worker_factory(ScanTarget(1, 9), _hooks())  # type: ignore[attr-defined]

    with pytest.raises(ValueError, match="inner failed") as raised:
        await worker.submit(
            item_id="item-priority",
            expected_old_name="Old",
            new_name="New",
            company_id="company-1",
        )

    assert sessions.close_calls == [1]
    assert raised.value.__notes__ == [
        "secondary submission cleanup failure: SubmissionPageCleanupError"
    ]


@pytest.mark.asyncio
async def test_cancel_outranks_inner_and_cleanup_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, core, _, context, sessions, _, workers, _ = (
        await _production_submission_service(
            monkeypatch,
            close_error=RuntimeError("manager close failed"),
        )
    )
    workers.outcomes["item-cancel-priority"] = ValueError("inner failed")
    close_release = asyncio.Event()
    context.close_releases.append(close_release)
    context.close_errors.append(RuntimeError("page close failed"))
    worker = core._worker_factory(ScanTarget(1, 9), _hooks())  # type: ignore[attr-defined]
    task = asyncio.create_task(
        worker.submit(
            item_id="item-cancel-priority",
            expected_old_name="Old",
            new_name="New",
            company_id="company-1",
        )
    )

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            await context.new_page_called.wait()
            await context.new_pages[0].close_started.wait()
            task.cancel("cancel-wins")
            await asyncio.sleep(0)
            assert not task.done()
            close_release.set()
            with pytest.raises(asyncio.CancelledError) as cancelled:
                await task
            assert cancelled.value.args == ("cancel-wins",)
            assert cancelled.value.__notes__ == [
                "secondary submission cleanup failure: ValueError",
                "secondary submission cleanup failure: SubmissionPageCleanupError",
            ]
    finally:
        close_release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert sessions.close_calls == [1]


@pytest.mark.asyncio
async def test_retirement_failure_stops_run_before_next_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = RetirementRepository()
    (
        local,
        _,
        _,
        context,
        sessions,
        _,
        workers,
        _,
    ) = await _production_submission_service(
        monkeypatch,
        repository=repository,
        close_error=RuntimeError("manager close failed"),
    )
    context.close_errors.append(RuntimeError("page close failed"))

    result = await local.confirm_and_continue(7, "Reviewer")

    assert result.run.state is SubmissionState.STOPPED_UNCERTAIN
    assert repository.claim_next_calls == 1
    assert len(workers.instances) == 1
    assert len(context.new_pages) == 1
    assert sessions.close_calls == [1]
    assert repository.failures == [
        (2, True, "SubmissionPageCleanupError")
    ]
