"""Explicit, local-only application services used by the console."""

import asyncio
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from ozon_repair.browser.company_observer import ListRequestCompanyObserver
from ozon_repair.browser.login import LoginState, detect_login_state
from ozon_repair.browser.rendered_products import RenderedProductTextCollector
from ozon_repair.browser.sessions import BrowserSessionManager
from ozon_repair.browser.shop_context import verify_company
from ozon_repair.candidates.service import CandidateGenerationResult
from ozon_repair.domain.models import ScanTarget
from ozon_repair.orchestration.account_operations import (
    AccountOperationCoordinator,
    AccountOperationLease,
)
from ozon_repair.orchestration.runner import ScanRunner, ScanSummary
from ozon_repair.orchestration.scheduler import should_offer_makeup_run
from ozon_repair.ozon.classifier import TitleErrorClassifier
from ozon_repair.ozon.scanner import ProductScanner, RenderedTextCollector
from ozon_repair.ozon.transport import (
    AuthenticationRequired,
    PageFetchTransport,
    RateLimited,
    ServerUnavailable,
)
from ozon_repair.repair.browser_requests import BrowserRequestTransport
from ozon_repair.repair.real_diagnostic import RealTitleSubmitter
from ozon_repair.repair.worker import RepairWorker, SubmissionResult
from ozon_repair.repositories.accounts import AccountRepository
from ozon_repair.repositories.errors import ProductErrorRepository
from ozon_repair.repositories.submissions import SubmissionConflict, SubmissionRepository
from ozon_repair.repositories.tasks import TaskRepository
from ozon_repair.reviews.service import ApprovedReview, PreparedReview
from ozon_repair.submissions.errors import SubmissionPageCleanupError
from ozon_repair.submissions.models import (
    SubmissionBatchPreview,
    SubmissionDiagnosticPreview,
    SubmissionRunDetail,
    SubmissionState,
)
from ozon_repair.submissions.service import (
    SubmissionHooks,
    SubmissionService,
    SubmissionWorker,
)

SELLER_LOGIN_PAGE = "https://seller.ozon.ru/app/products/?filter=validation_state_fail"


class ContractProfileUnavailable(RuntimeError):
    """The local client has no approved Ozon contract profile."""


class FormalModeDisabled(RuntimeError):
    """Formal repair/submission is intentionally unavailable in this phase."""


class ScanTargetRejected(RuntimeError):
    """The selected scan pair cannot be used for a supervised scan."""


class LoginRequiredForScan(RuntimeError):
    """The employee must complete login in the managed Chrome window."""


def _add_secondary_error(primary: BaseException, secondary: BaseException) -> None:
    primary.add_note(
        f"secondary submission cleanup failure: {type(secondary).__name__}"
    )


async def _await_owned_task(
    task: asyncio.Task[Any],
    first_cancel: asyncio.CancelledError | None = None,
) -> tuple[Any | None, BaseException | None, asyncio.CancelledError | None]:
    owner = asyncio.current_task()
    seen_cancel_requests = owner.cancelling() if first_cancel is not None else 0
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as error:
            cancel_requests = owner.cancelling()
            if cancel_requests > seen_cancel_requests:
                if first_cancel is None:
                    first_cancel = error
                seen_cancel_requests = cancel_requests
                continue
            break
        except BaseException:
            break

    try:
        return task.result(), None, first_cancel
    except BaseException as error:
        return None, error, first_cancel


@dataclass
class _ManagedSubmissionWorker:
    context: Any
    sessions: BrowserSessionManager
    account_id: int
    selected_target: ScanTarget
    expected_target: ScanTarget
    verify_company: Callable[[str], Awaitable[None]]
    hooks: SubmissionHooks
    real_contract_diagnostic: bool = False

    async def submit(
        self,
        *,
        item_id: str,
        expected_old_name: str,
        new_name: str,
        company_id: str,
        offer_id: str = "",
    ) -> SubmissionResult:
        if self.selected_target != self.expected_target:
            raise ScanTargetRejected("submission target changed")

        create_task = asyncio.create_task(self.context.new_page())
        page, create_error, first_cancel = await _await_owned_task(create_task)
        if page is None:
            if first_cancel is not None:
                if create_error is not None:
                    _add_secondary_error(first_cancel, create_error)
                raise first_cancel
            assert create_error is not None
            raise create_error

        result: SubmissionResult | None = None
        inner_error: BaseException | None = None
        if first_cancel is None:
            try:
                if self.real_contract_diagnostic:
                    worker = RealTitleSubmitter(
                        page=page,
                        verify_company=self.verify_company,
                        on_submission_started=self.hooks.submission_started,
                        on_diagnostic_observed=self.hooks.diagnostic_observed,
                    )
                else:
                    transport = BrowserRequestTransport(page)
                    worker = RepairWorker(
                        page=page,
                        verify_company=self.verify_company,
                        request_transport=transport,
                        on_draft_saved=self.hooks.draft_saved,
                        on_submission_started=self.hooks.submission_started,
                    )
                result = await worker.submit(
                    item_id=item_id,
                    expected_old_name=expected_old_name,
                    new_name=new_name,
                    company_id=company_id,
                    offer_id=offer_id,
                )
            except asyncio.CancelledError as error:
                first_cancel = error
            except BaseException as error:
                inner_error = error

        cleanup_task = asyncio.create_task(self._close_or_retire(page))
        _, cleanup_error, first_cancel = await _await_owned_task(
            cleanup_task,
            first_cancel,
        )
        if first_cancel is not None:
            if inner_error is not None:
                _add_secondary_error(first_cancel, inner_error)
            if cleanup_error is not None:
                _add_secondary_error(first_cancel, cleanup_error)
            raise first_cancel
        if inner_error is not None:
            if cleanup_error is not None:
                _add_secondary_error(inner_error, cleanup_error)
            raise inner_error
        if cleanup_error is not None:
            raise cleanup_error
        assert result is not None
        return result

    async def _close_or_retire(self, page: Any) -> None:
        try:
            await page.close()
        except BaseException as page_error:
            retirement_error: BaseException | None = None
            try:
                await self.sessions.close(account_id=self.account_id)
            except BaseException as error:
                retirement_error = error
            cleanup_error = SubmissionPageCleanupError(
                "dedicated submission page close failed; account was retired"
            )
            if retirement_error is not None:
                _add_secondary_error(cleanup_error, retirement_error)
            raise cleanup_error from page_error


class AccountService(Protocol):
    def create_account(self, account_code: str, email_hint: str) -> dict[str, object]: ...
    def list_accounts(self) -> list[dict[str, object]]: ...
    def create_shop(
        self, account_id: int, company_id: str, display_name: str
    ) -> dict[str, object]: ...
    def list_shops(self, account_id: int) -> list[dict[str, object]]: ...


class LoginService(Protocol):
    async def initialize(self, account_id: int) -> dict[str, str]: ...
    async def reverify(self, account_id: int) -> dict[str, str]: ...


class ScanControlService(Protocol):
    async def scan(self, target: ScanTarget | None = None) -> dict[str, object]: ...
    async def simulate(self) -> dict[str, str]: ...
    async def pause(self) -> dict[str, str]: ...
    async def resume(self) -> dict[str, str]: ...
    async def stop(self) -> dict[str, str]: ...
    async def formal(self) -> dict[str, str]: ...


class CandidateService(Protocol):
    def generate(self, target: ScanTarget) -> CandidateGenerationResult: ...
    def preview(self, target: ScanTarget) -> dict[str, object]: ...


class ReviewService(Protocol):
    def prepare(self, target: ScanTarget) -> PreparedReview: ...
    def get(self, target: ScanTarget, batch_id: int) -> PreparedReview: ...
    def approve(
        self,
        target: ScanTarget,
        batch_id: int,
        reviewer_name: str,
        confirmed_sample_ids: tuple[int, ...],
        confirmed: bool,
    ) -> ApprovedReview: ...


class SubmissionControlService(Protocol):
    async def submit_canary(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionRunDetail: ...

    async def confirm_and_continue(
        self, run_id: int, reviewer_name: str
    ) -> SubmissionRunDetail: ...

    def reserve_confirmation(
        self, run_id: int
    ) -> "SubmissionConfirmationReservation": ...

    def preview_batch(
        self, target: ScanTarget, review_batch_id: int, *, limit: int
    ) -> SubmissionBatchPreview: ...

    def reserve_batch(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        limit: int,
        reviewer_name: str,
        expected_selection_digest: str,
    ) -> "SubmissionBatchReservation": ...

    def preview_three_item_pilot(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionBatchPreview: ...

    def reserve_three_item_pilot(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        reviewer_name: str,
        expected_selection_digest: str,
    ) -> "SubmissionThreeItemPilotReservation": ...

    def preview_single_diagnostic(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionDiagnosticPreview: ...

    def reserve_single_diagnostic(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        expected_task_id: int,
        expected_item_id: str,
        expected_selection_digest: str,
    ) -> "SubmissionDiagnosticReservation": ...

    def request_stop(self, run_id: int) -> SubmissionRunDetail: ...
    def get(self, run_id: int) -> SubmissionRunDetail: ...


class SubmissionConfirmationReservation(Protocol):
    async def execute(self, reviewer_name: str) -> SubmissionRunDetail: ...

    def release(self) -> None: ...


class SubmissionBatchReservation(Protocol):
    run_id: int

    async def execute(self) -> SubmissionRunDetail: ...

    def release(self) -> None: ...


class SubmissionThreeItemPilotReservation(Protocol):
    run_id: int

    async def execute(self) -> SubmissionRunDetail: ...

    def release(self) -> None: ...


class SubmissionDiagnosticReservation(Protocol):
    run_id: int

    async def execute(self) -> SubmissionRunDetail: ...

    def release(self) -> None: ...


class QueryService(Protocol):
    def stats(self) -> dict[str, object]: ...
    def history(self) -> list[dict[str, object]]: ...
    def makeup(self) -> dict[str, object]: ...
    def task_history(self) -> list[dict[str, object]]: ...


def _mask_email(value: str) -> str:
    if "@" not in value:
        return "[REDACTED]"
    return "[REDACTED]@" + value.rsplit("@", 1)[1]


@dataclass
class LocalAccountService:
    repository: AccountRepository

    def create_account(self, account_code: str, email_hint: str) -> dict[str, object]:
        account = self.repository.create_account(
            account_code=account_code,
            email_hint=email_hint,
            user_data_dir=f"profiles/{account_code}",
        )
        return {"id": account.id, "account_code": account.account_code, "status": account.status}

    def list_accounts(self) -> list[dict[str, object]]:
        return [
            {
                "id": row["id"],
                "account_code": row["account_code"],
                "status": row["status"],
                "email": _mask_email(row["email_hint"]),
            }
            for row in self.repository.list_accounts()
        ]

    def create_shop(self, account_id: int, company_id: str, display_name: str) -> dict[str, object]:
        shop = self.repository.create_shop(account_id, company_id, display_name)
        return {
            "id": shop.id,
            "account_id": shop.account_id,
            "company_id": shop.company_id,
            "display_name": shop.display_name,
            "enabled": shop.enabled,
        }

    def list_shops(self, account_id: int) -> list[dict[str, object]]:
        return [shop.__dict__ for shop in self.repository.list_shops_for_account(account_id)]


@dataclass
class LocalLoginService:
    repository: AccountRepository
    sessions: BrowserSessionManager | None = None
    coordinator: AccountOperationCoordinator = field(
        default_factory=AccountOperationCoordinator
    )

    async def _state(self, account_id: int, status: str, navigate: bool) -> dict[str, str]:
        async with self.coordinator.hold(account_id):
            self.repository.get_account(account_id)
            if self.sessions is None:
                return {"account_id": str(account_id), "status": status}
            context = await self.sessions.get_or_activate(account_id=account_id)
            pages = getattr(context, "pages", [])
            if not pages:
                page = await context.new_page()
            else:
                page = pages[0]
            if navigate:
                await page.goto(SELLER_LOGIN_PAGE)
            if not getattr(page, "url", ""):
                return {"account_id": str(account_id), "status": "browser_opened"}
            return {
                "account_id": str(account_id),
                "status": str(await detect_login_state(page)),
            }

    async def initialize(self, account_id: int) -> dict[str, str]:
        return await self._state(account_id, "waiting_for_browser_login", True)

    async def reverify(self, account_id: int) -> dict[str, str]:
        return await self._state(account_id, "waiting_for_browser_verification", False)


@dataclass
class LocalSubmissionService:
    """Bind the controlled core service to one verified managed Chrome page."""

    repository: SubmissionRepository
    accounts: AccountRepository
    sessions: BrowserSessionManager | None = None
    coordinator: AccountOperationCoordinator = field(
        default_factory=AccountOperationCoordinator
    )
    observer: object | None = None
    redact: Callable[[str], str] = str
    real_contract_diagnostic: bool = False
    _account_locks: dict[int, asyncio.Lock] = field(
        default_factory=dict, init=False, repr=False
    )

    async def submit_canary(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionRunDetail:
        async with self.coordinator.hold(target.account_id):
            async with self._account_lock(target.account_id):
                service = await self._service_for(target)
                return await service.submit_canary(target, review_batch_id)

    async def confirm_and_continue(
        self, run_id: int, reviewer_name: str
    ) -> SubmissionRunDetail:
        reservation = self.reserve_confirmation(run_id)
        return await reservation.execute(reviewer_name)

    def reserve_confirmation(self, run_id: int) -> "_LocalConfirmationReservation":
        if self.real_contract_diagnostic:
            raise FormalModeDisabled(
                "real contract diagnostic mode never continues beyond one canary"
            )
        detail = self.repository.get(run_id)
        if detail.run.state is not SubmissionState.AWAITING_CANARY_CONFIRMATION:
            raise SubmissionConflict("Canary is not awaiting confirmation")
        lease = self.coordinator.acquire(detail.run.account_id)
        return _LocalConfirmationReservation(
            self, run_id, detail.run.account_id, lease
        )

    def preview_batch(
        self, target: ScanTarget, review_batch_id: int, *, limit: int
    ) -> SubmissionBatchPreview:
        return self.repository.preview_batch(target, review_batch_id, limit=limit)

    def preview_three_item_pilot(
        self,
        target: ScanTarget,
        review_batch_id: int,
    ) -> SubmissionBatchPreview:
        if not self.real_contract_diagnostic:
            raise FormalModeDisabled(
                "three-item pilot requires real contract diagnostic mode"
            )
        return self.repository.preview_three_item_pilot(target, review_batch_id)

    def reserve_three_item_pilot(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        reviewer_name: str,
        expected_selection_digest: str,
    ) -> "_LocalThreeItemPilotReservation":
        if not self.real_contract_diagnostic:
            raise FormalModeDisabled(
                "three-item pilot requires real contract diagnostic mode"
            )
        lease = self.coordinator.acquire(target.account_id)
        try:
            run = self.repository.create_three_item_pilot(
                target,
                review_batch_id,
                reviewer_name=reviewer_name,
                expected_selection_digest=expected_selection_digest,
            )
        except BaseException:
            lease.release()
            raise
        return _LocalThreeItemPilotReservation(
            self, run.id, target.account_id, lease
        )

    def preview_single_diagnostic(
        self,
        target: ScanTarget,
        review_batch_id: int,
    ) -> SubmissionDiagnosticPreview:
        if not self.real_contract_diagnostic:
            raise FormalModeDisabled(
                "single-item submission requires real contract diagnostic mode"
            )
        return self.repository.preview_single_diagnostic(target, review_batch_id)

    def reserve_single_diagnostic(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        expected_task_id: int,
        expected_item_id: str,
        expected_selection_digest: str,
    ) -> "_LocalDiagnosticReservation":
        if not self.real_contract_diagnostic:
            raise FormalModeDisabled(
                "single-item submission requires real contract diagnostic mode"
            )
        lease = self.coordinator.acquire(target.account_id)
        try:
            run = self.repository.create_single_diagnostic(
                target,
                review_batch_id,
                expected_task_id=expected_task_id,
                expected_item_id=expected_item_id,
                expected_selection_digest=expected_selection_digest,
            )
        except BaseException:
            lease.release()
            raise
        return _LocalDiagnosticReservation(self, run.id, target.account_id, lease)

    def reserve_batch(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        limit: int,
        reviewer_name: str,
        expected_selection_digest: str,
    ) -> "_LocalBatchReservation":
        if self.real_contract_diagnostic:
            raise FormalModeDisabled(
                "real contract diagnostic mode never starts a bounded batch"
            )
        lease = self.coordinator.acquire(target.account_id)
        try:
            run = self.repository.create_batch(
                target,
                review_batch_id,
                limit=limit,
                reviewer_name=reviewer_name,
                expected_selection_digest=expected_selection_digest,
            )
        except BaseException:
            lease.release()
            raise
        return _LocalBatchReservation(self, run.id, target.account_id, lease)

    async def _confirm_and_continue_reserved(
        self, run_id: int, account_id: int, reviewer_name: str
    ) -> SubmissionRunDetail:
        async with self._account_lock(account_id):
            detail = self.repository.get(run_id)
            if detail.run.account_id != account_id:
                raise SubmissionConflict("submission confirmation account changed")
            if detail.run.state is not SubmissionState.AWAITING_CANARY_CONFIRMATION:
                raise SubmissionConflict("Canary is not awaiting confirmation")
            target = ScanTarget(detail.run.account_id, detail.run.shop_id)
            service = await self._service_for(target)
            return await service.confirm_and_continue(run_id, reviewer_name)

    def request_stop(self, run_id: int) -> SubmissionRunDetail:
        self.repository.request_stop(run_id)
        return self.repository.get(run_id)

    def get(self, run_id: int) -> SubmissionRunDetail:
        return self.repository.get(run_id)

    def recover_interrupted(self) -> int:
        return self.repository.recover_interrupted()

    def _account_lock(self, account_id: int) -> asyncio.Lock:
        lock = self._account_locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._account_locks[account_id] = lock
        return lock

    async def _service_for(self, target: ScanTarget) -> SubmissionService:
        account = self.accounts.get_account(target.account_id)
        shop = self.accounts.get_shop(target.shop_id)
        if not account.enabled or not shop.enabled or shop.account_id != account.id:
            raise ScanTargetRejected("selected account and shop are not an enabled pair")
        if self.sessions is None:
            raise FormalModeDisabled("submission browser session is not configured")
        context = await self.sessions.get_or_activate(account_id=account.id)
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto(SELLER_LOGIN_PAGE, wait_until="domcontentloaded")
        if await detect_login_state(page) is not LoginState.AUTHENTICATED:
            raise LoginRequiredForScan("Ozon login requires employee verification")
        observer = self.observer or ListRequestCompanyObserver()
        observed = await observer.observe(page)  # type: ignore[attr-defined]
        verify_company(expected=shop.company_id, observed=observed)

        async def verify_target_company(expected: str) -> None:
            current = await observer.observe(page)  # type: ignore[attr-defined]
            verify_company(expected=expected, observed=current)

        def worker_factory(
            selected: ScanTarget, hooks: SubmissionHooks
        ) -> SubmissionWorker:
            return _ManagedSubmissionWorker(
                context=context,
                sessions=self.sessions,
                account_id=account.id,
                selected_target=selected,
                expected_target=target,
                verify_company=verify_target_company,
                hooks=hooks,
                real_contract_diagnostic=self.real_contract_diagnostic,
            )

        def company_id_for_target(selected: ScanTarget) -> str:
            if selected != target:
                raise ScanTargetRejected("submission target changed")
            return shop.company_id

        return SubmissionService(
            repository=self.repository,
            worker_factory=worker_factory,
            company_id_for_target=company_id_for_target,
            redact=self.redact,
        )


@dataclass
class _LocalConfirmationReservation:
    service: LocalSubmissionService
    run_id: int
    account_id: int
    lease: AccountOperationLease
    _started: bool = field(default=False, init=False, repr=False)

    async def execute(self, reviewer_name: str) -> SubmissionRunDetail:
        if self._started:
            raise SubmissionConflict("submission confirmation reservation is already used")
        self._started = True
        try:
            return await self.service._confirm_and_continue_reserved(
                self.run_id, self.account_id, reviewer_name
            )
        finally:
            self.lease.release()

    def release(self) -> None:
        self.lease.release()


@dataclass
class _LocalBatchReservation:
    service: LocalSubmissionService
    run_id: int
    account_id: int
    lease: AccountOperationLease
    _started: bool = field(default=False, init=False, repr=False)

    async def execute(self) -> SubmissionRunDetail:
        if self._started:
            raise SubmissionConflict("batch reservation is already used")
        self._started = True
        try:
            async with self.service._account_lock(self.account_id):
                detail = self.service.repository.get(self.run_id)
                if detail.run.account_id != self.account_id:
                    raise SubmissionConflict("bounded submission account changed")
                target = ScanTarget(detail.run.account_id, detail.run.shop_id)
                core = await self.service._service_for(target)
                return await core.run_batch(self.run_id)
        except BaseException as error:
            try:
                self.service.repository.request_stop(self.run_id)
            except BaseException as stop_error:
                _add_secondary_error(error, stop_error)
            raise
        finally:
            self.lease.release()

    def release(self) -> None:
        try:
            if not self._started:
                self.service.repository.request_stop(self.run_id)
        finally:
            self.lease.release()


@dataclass
class _LocalThreeItemPilotReservation:
    service: LocalSubmissionService
    run_id: int
    account_id: int
    lease: AccountOperationLease
    _started: bool = field(default=False, init=False, repr=False)

    async def execute(self) -> SubmissionRunDetail:
        if self._started:
            raise SubmissionConflict("three-item pilot reservation is already used")
        self._started = True
        try:
            async with self.service._account_lock(self.account_id):
                detail = self.service.repository.get(self.run_id)
                if detail.run.account_id != self.account_id:
                    raise SubmissionConflict("three-item pilot account changed")
                target = ScanTarget(detail.run.account_id, detail.run.shop_id)
                core = await self.service._service_for(target)
                return await core.run_three_item_pilot(self.run_id)
        except BaseException as error:
            try:
                self.service.repository.request_stop(self.run_id)
            except BaseException as stop_error:
                _add_secondary_error(error, stop_error)
            raise
        finally:
            self.lease.release()

    def release(self) -> None:
        try:
            if not self._started:
                self.service.repository.request_stop(self.run_id)
        finally:
            self.lease.release()


@dataclass
class _LocalDiagnosticReservation:
    service: LocalSubmissionService
    run_id: int
    account_id: int
    lease: AccountOperationLease
    _started: bool = field(default=False, init=False, repr=False)

    async def execute(self) -> SubmissionRunDetail:
        if self._started:
            raise SubmissionConflict("diagnostic reservation is already used")
        self._started = True
        try:
            async with self.service._account_lock(self.account_id):
                detail = self.service.repository.get(self.run_id)
                if detail.run.account_id != self.account_id:
                    raise SubmissionConflict("diagnostic submission account changed")
                target = ScanTarget(detail.run.account_id, detail.run.shop_id)
                core = await self.service._service_for(target)
                return await core.run_single_diagnostic(self.run_id)
        except BaseException as error:
            try:
                self.service.repository.request_stop(self.run_id)
            except BaseException as stop_error:
                _add_secondary_error(error, stop_error)
            raise
        finally:
            self.lease.release()

    def release(self) -> None:
        try:
            if not self._started:
                self.service.repository.request_stop(self.run_id)
        finally:
            self.lease.release()


@dataclass
class LocalScanControlService:
    """Production local service: it never substitutes an unconfigured scan."""

    state: str = "idle"
    repository: AccountRepository | None = None
    factory: Callable[[], sqlite3.Connection] | None = None
    sessions: BrowserSessionManager | None = None
    coordinator: AccountOperationCoordinator = field(
        default_factory=AccountOperationCoordinator
    )
    observer: object | None = None
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    rendered_collector_factory: Callable[[object], RenderedTextCollector] = (
        RenderedProductTextCollector
    )

    async def scan(self, target: ScanTarget | None = None) -> dict[str, object]:
        if target is None:
            raise ScanTargetRejected("account and shop selection is required")
        async with self.coordinator.hold(target.account_id):
            return await self._scan_locked(target)

    async def _scan_locked(self, target: ScanTarget) -> dict[str, object]:
        if self.repository is None or self.factory is None or self.sessions is None:
            raise ScanTargetRejected("Ozon browser session is not configured")
        account = self.repository.get_account(target.account_id)
        shop = self.repository.get_shop(target.shop_id)
        if not account.enabled or not shop.enabled or shop.account_id != account.id:
            raise ScanTargetRejected("selected account and shop are not an enabled pair")
        context = await self.sessions.get_or_activate(account_id=account.id)
        page = context.pages[0] if context.pages else await context.new_page()
        if await detect_login_state(page) is not LoginState.AUTHENTICATED:
            raise LoginRequiredForScan("Ozon login requires employee verification")
        observer = self.observer or ListRequestCompanyObserver()
        observed = await observer.observe(page)  # type: ignore[attr-defined]
        verify_company(expected=shop.company_id, observed=observed)
        summary = await self._scan_with_retry(
            page=page, shop_id=shop.id, company_id=shop.company_id
        )
        return {
            "state": "completed",
            "account_code": account.account_code,
            "shop": shop.display_name,
            "products_seen": summary.products_seen,
            "errors_seen": summary.errors_seen,
            "tasks_created": summary.tasks_created,
        }

    async def _scan_with_retry(
        self, *, page: object, shop_id: int, company_id: str
    ) -> ScanSummary:
        for attempt in range(2):
            try:
                runner = ScanRunner(
                    scanner=ProductScanner(
                        PageFetchTransport(page),
                        max_pages=1,
                        rendered_text_collector=self.rendered_collector_factory(page),
                    ),
                    classifier=TitleErrorClassifier(),
                    snapshot_repository=ProductErrorRepository(self.factory),  # type: ignore[arg-type]
                    task_repository=TaskRepository(self.factory),  # type: ignore[arg-type]
                    shop_company_ids={shop_id: company_id},
                )
                return await runner.scan_shop(shop_id=shop_id)
            except AuthenticationRequired as exc:
                raise LoginRequiredForScan(
                    "Ozon login requires employee verification"
                ) from exc
            except RateLimited:
                raise
            except (ServerUnavailable, TimeoutError):
                if attempt == 1:
                    raise
                await self.sleep(1.0)
        raise AssertionError("unreachable scan retry state")

    async def simulate(self) -> dict[str, str]:
        raise ContractProfileUnavailable("Ozon contract profile not configured")

    async def pause(self) -> dict[str, str]:
        self.state = "paused"
        return {"state": self.state}

    async def resume(self) -> dict[str, str]:
        self.state = "idle"
        return {"state": self.state}

    async def stop(self) -> dict[str, str]:
        self.state = "stopped"
        return {"state": self.state}

    async def formal(self) -> dict[str, str]:
        raise FormalModeDisabled("formal repair and submission are disabled")


@dataclass
class LocalQueryService:
    factory: Callable[[], sqlite3.Connection]
    schedule_time: str = "08:00"
    timezone: str = "Asia/Shanghai"
    clock: Callable[[], datetime] | None = None

    def stats(self) -> dict[str, object]:
        with closing(self.factory()) as connection:
            accounts = connection.execute("SELECT count(*) FROM accounts").fetchone()[0]
            shops = connection.execute("SELECT count(*) FROM shops").fetchone()[0]
        return {"accounts": accounts, "shops": shops, "mode": "scan-only"}

    def history(self) -> list[dict[str, object]]:
        with closing(self.factory()) as connection:
            rows = connection.execute(
                "SELECT id, mode, started_at, ended_at, result, circuit_reason "
                "FROM runs ORDER BY id DESC LIMIT 50"
            ).fetchall()
        return [dict(row) for row in rows]

    def task_history(self) -> list[dict[str, object]]:
        with closing(self.factory()) as connection:
            rows = connection.execute(
                "SELECT id, shop_id, item_id, status, updated_at, last_error_message "
                "FROM repair_tasks ORDER BY updated_at DESC LIMIT 50"
            ).fetchall()
        return [dict(row) for row in rows]

    def makeup(self) -> dict[str, object]:
        with closing(self.factory()) as connection:
            row = connection.execute(
                "SELECT max(ended_at) FROM runs WHERE result='succeeded'"
            ).fetchone()
        last_success = row[0]
        last_date = (
            datetime.fromisoformat(last_success).astimezone(ZoneInfo(self.timezone)).date().isoformat()
            if last_success
            else None
        )
        now = self.clock() if self.clock else datetime.now(ZoneInfo(self.timezone))
        return {
            "needed": should_offer_makeup_run(
                now=now, schedule_time=self.schedule_time, last_success_date=last_date
            ),
            "last_successful_run_at": last_success,
        }

    def begin_run(self, mode: str) -> int:
        now = datetime.now(UTC).isoformat()
        with closing(self.factory()) as connection, connection:
            return connection.execute(
                "INSERT INTO runs(mode, started_at) VALUES (?, ?)", (mode, now)
            ).lastrowid

    def finish_run(self, run_id: int, result: str, error: str | None = None) -> None:
        now = datetime.now(UTC).isoformat()
        with closing(self.factory()) as connection, connection:
            connection.execute(
                "UPDATE runs SET ended_at=?, result=?, circuit_reason=? "
                "WHERE id=? AND result IS NULL",
                (now, result, error, run_id),
            )

    def stop_active_run(self) -> bool:
        now = datetime.now(UTC).isoformat()
        with closing(self.factory()) as connection, connection:
            return connection.execute(
                "UPDATE runs SET ended_at=?, result='stopped' WHERE id=("
                "SELECT id FROM runs WHERE result IS NULL ORDER BY id DESC LIMIT 1)",
                (now,),
            ).rowcount == 1
