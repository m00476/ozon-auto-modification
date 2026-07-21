"""Fail-closed orchestration for read-only Seller error-contract discovery."""

import asyncio
import inspect
import math
import re
from collections.abc import Awaitable, Callable
from typing import Any, ClassVar, Protocol
from urllib.parse import urlsplit

from ozon_repair.browser.company_observer import ListRequestCompanyObserver
from ozon_repair.browser.login import LoginState, detect_login_state
from ozon_repair.browser.sessions import BrowserSessionManager
from ozon_repair.browser.shop_context import verify_company
from ozon_repair.domain.models import Account, ScanTarget, Shop
from ozon_repair.error_contract.evaluator import evaluate_contract, normalize_error_text
from ozon_repair.error_contract.extractor import TitleErrorEvidenceExtractor
from ozon_repair.error_contract.guard import ReadOnlyDiscoveryGuard, WriteRequestBlocked
from ozon_repair.error_contract.models import (
    ComparisonResult,
    ContractEvaluation,
    DiscoverySample,
    PageErrorEvidence,
    ResponseCandidate,
)
from ozon_repair.error_contract.observer import SellerErrorNetworkObserver
from ozon_repair.error_contract.page_reader import SellerPageEvidenceReader
from ozon_repair.orchestration.account_operations import (
    AccountOperationCoordinator,
    AccountOperationLease,
)
from ozon_repair.security.redaction import redact as redact_value


class ErrorContractDiscoveryRejected(RuntimeError):
    """A preflight check rejected discovery before a run was started."""


class ErrorContractDiscoveryFailed(RuntimeError):
    """A started discovery run was safely terminalized as failed."""


class AccountReader(Protocol):
    def get_account(self, account_id: int) -> Account: ...

    def get_shop(self, shop_id: int) -> Shop: ...


class ErrorContractRepositoryLike(Protocol):
    def recover_interrupted(self) -> int: ...

    def start(self, target: ScanTarget, requested_samples: int) -> int: ...

    def complete(
        self,
        run_id: int,
        samples: tuple[DiscoverySample, ...],
        evaluation: ContractEvaluation,
        *,
        observed_response_count: int,
        candidate_count: int,
    ) -> None: ...

    def fail(
        self,
        run_id: int,
        error_type: str,
        error_message: str,
        *,
        blocked_request_method: object = None,
        blocked_request_path: object = None,
    ) -> None: ...

    def update_progress(
        self, run_id: int, stage: str, *counts: int
    ) -> None: ...

    def get(self, run_id: int) -> dict[str, object]: ...


class LoginDetector(Protocol):
    def __call__(self, page: object) -> Awaitable[LoginState]: ...


class CompanyObserver(Protocol):
    async def observe(self, page: object) -> str: ...


class NetworkObserver(Protocol):
    def capture(self, page: object) -> Any: ...


class DiscoveryGuard(Protocol):
    def protect(self, page: object) -> Any: ...


class PageReader(Protocol):
    async def read(
        self, page: object, candidate: ResponseCandidate
    ) -> PageErrorEvidence: ...


class ListNavigator(Protocol):
    async def advance(self, page: object) -> bool: ...

    async def page_signature(
        self, page: object, *, after_sequence: int
    ) -> str | None: ...


class VerifiedListPageIdentityReader(Protocol):
    """Provide an identity proven from stable Seller list-page evidence."""

    async def read(self, page: object, *, after_sequence: int) -> str: ...


_NEXT_PAGE = re.compile(r"^(?:下一页|Следующая|Next)$", re.IGNORECASE)


class SellerErrorListNavigator:
    """Click one uniquely visible, enabled semantic next-page button."""

    def __init__(
        self, identity_reader: VerifiedListPageIdentityReader | None = None
    ) -> None:
        self._identity_reader = identity_reader

    async def advance(self, page: object) -> bool:
        buttons = page.get_by_role("button", name=_NEXT_PAGE)  # type: ignore[attr-defined]
        visible: list[Any] = []
        for index in range(await buttons.count()):
            button = buttons.nth(index)
            if await button.is_visible():
                visible.append(button)
        if not visible:
            return False
        if len(visible) != 1:
            raise RuntimeError("seller list next-page control is ambiguous")
        button = visible[0]
        if not await button.is_enabled():
            return False
        await button.click()
        return True

    async def page_signature(
        self, page: object, *, after_sequence: int
    ) -> str | None:
        """Read a stable identity without using title-error candidate evidence."""

        self._verify_list_url(str(page.url))  # type: ignore[attr-defined]
        if self._identity_reader is None:
            raise RuntimeError("seller list stable identity is unavailable")
        raw_signature = await self._identity_reader.read(
            page, after_sequence=after_sequence
        )
        if not isinstance(raw_signature, str):
            raise RuntimeError("seller list stable identity is unavailable")
        signature = normalize_error_text(raw_signature)
        if not signature:
            raise RuntimeError("seller list stable identity is unavailable")
        return signature

    @staticmethod
    def _verify_list_url(url: str) -> None:
        try:
            parsed = urlsplit(url)
            trusted = (
                parsed.scheme == "https"
                and parsed.hostname == "seller.ozon.ru"
                and parsed.port in (None, 443)
                and parsed.username is None
                and parsed.password is None
                and parsed.path.rstrip("/") == "/app/products"
            )
            if not trusted:
                raise ValueError
        except (TypeError, ValueError):
            raise RuntimeError("seller list stable identity is unavailable") from None


class _DiscoveryInvariantError(RuntimeError):
    """Internal fixed-message fail-closed invariant."""


class ErrorContractDiscoveryService:
    REQUESTED_SAMPLES: ClassVar[int] = 30
    FIXED_TARGET: ClassVar[ScanTarget] = ScanTarget(account_id=1, shop_id=1)
    MAX_PAGE_ACTIONS: ClassVar[int] = 100

    def __init__(
        self,
        *,
        accounts: AccountReader,
        repository: ErrorContractRepositoryLike,
        sessions: BrowserSessionManager | None = None,
        login_detector: LoginDetector = detect_login_state,
        company_observer: CompanyObserver | None = None,
        network_observer: NetworkObserver | None = None,
        guard: DiscoveryGuard | None = None,
        page_reader: PageReader | None = None,
        list_navigator: ListNavigator | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        redact: Callable[[str], str] | None = None,
        response_wait_attempts: int = 20,
        response_wait_interval_seconds: float = 0.05,
        coordinator: AccountOperationCoordinator | None = None,
    ) -> None:
        if (
            isinstance(response_wait_attempts, bool)
            or not isinstance(response_wait_attempts, int)
            or response_wait_attempts <= 0
        ):
            raise ValueError("response_wait_attempts must be a positive integer")
        if (
            isinstance(response_wait_interval_seconds, bool)
            or not isinstance(response_wait_interval_seconds, (int, float))
            or not math.isfinite(response_wait_interval_seconds)
            or response_wait_interval_seconds <= 0
        ):
            raise ValueError("response wait interval must be a positive number")
        self.accounts = accounts
        self.repository = repository
        self.sessions = sessions
        self.login_detector = login_detector
        self.company_observer = company_observer or ListRequestCompanyObserver()
        self.network_observer = network_observer or SellerErrorNetworkObserver(
            TitleErrorEvidenceExtractor()
        )
        self.guard = guard or ReadOnlyDiscoveryGuard()
        self.page_reader = page_reader or SellerPageEvidenceReader()
        self.list_navigator = list_navigator or SellerErrorListNavigator(
            identity_reader=self.network_observer  # type: ignore[arg-type]
        )
        self.sleep = sleep
        self.redact = redact or (lambda value: str(redact_value(value)))
        self.response_wait_attempts = response_wait_attempts
        self.response_wait_interval_seconds = float(response_wait_interval_seconds)
        self.coordinator = coordinator or AccountOperationCoordinator()
        self._tasks: dict[int, asyncio.Task[None]] = {}

    async def discover(self, target: ScanTarget) -> dict[str, object]:
        _, task, run_id = await self._start_internal(target, include_detail=False)
        await task
        return self.repository.get(run_id)

    async def start(self, target: ScanTarget) -> dict[str, object]:
        detail, _, _ = await self._start_internal(target, include_detail=True)
        assert detail is not None
        return detail

    async def _start_internal(
        self, target: ScanTarget, *, include_detail: bool
    ) -> tuple[dict[str, object] | None, asyncio.Task[None], int]:
        lease = self.coordinator.acquire(target.account_id)
        try:
            _, shop, page = await self._browser_preflight(target)
        except BaseException:
            lease.release()
            raise

        loop = asyncio.get_running_loop()
        started: asyncio.Future[int] = loop.create_future()
        registered = asyncio.Event()
        task = asyncio.create_task(
            self._run_background(
                target=target,
                shop=shop,
                page=page,
                lease=lease,
                started=started,
                registered=registered,
            )
        )
        try:
            run_id = await started
        except BaseException:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        self._tasks[run_id] = task
        task.add_done_callback(
            lambda completed, value=run_id: self._consume_task(value, completed)
        )
        registered.set()
        try:
            detail = self.repository.get(run_id) if include_detail else None
        except BaseException:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        return detail, task, run_id

    async def _browser_preflight(
        self, target: ScanTarget
    ) -> tuple[Account, Shop, object]:
        account, shop = self._preflight_target(target)
        if self.sessions is None:
            raise ErrorContractDiscoveryRejected(
                "error contract discovery browser session is not configured"
            )
        try:
            context = await self.sessions.get_or_activate(account_id=account.id)
            page = context.pages[0] if context.pages else await context.new_page()
            login_state = await self.login_detector(page)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            raise ErrorContractDiscoveryRejected(
                "error contract discovery browser preflight failed"
            ) from error
        if login_state is not LoginState.AUTHENTICATED:
            raise ErrorContractDiscoveryRejected(
                "Ozon login requires employee verification"
            )

        return account, shop, page

    async def _run_background(
        self,
        *,
        target: ScanTarget,
        shop: Shop,
        page: object,
        lease: AccountOperationLease,
        started: asyncio.Future[int],
        registered: asyncio.Event,
    ) -> None:
        try:
            await self._run_discovery_task(
                target=target,
                shop=shop,
                page=page,
                started=started,
                registered=registered,
            )
        finally:
            lease.release()

    async def _run_discovery_task(
        self,
        *,
        target: ScanTarget,
        shop: Shop,
        page: object,
        started: asyncio.Future[int],
        registered: asyncio.Event,
    ) -> None:
        run_id: int | None = None
        samples: tuple[DiscoverySample, ...] = ()
        evaluation: ContractEvaluation | None = None
        buffer: Any = None
        candidate_count = 0
        try:
            async with self.guard.protect(page):
                async with self.network_observer.capture(page) as observed:
                    buffer = observed
                    run_id = self.repository.start(target, self.REQUESTED_SAMPLES)
                    started.set_result(run_id)
                    await registered.wait()
                    baseline = int(observed.arrival_watermark)
                    observed_company = await self.company_observer.observe(page)
                    verify_company(
                        expected=shop.company_id,
                        observed=observed_company,
                    )
                    self._verify_seller_page(page)
                    await self._verify_seller_page_language(page)
                    first_page = await self._wait_and_drain(observed, baseline)
                    self.repository.update_progress(
                        run_id,
                        "listening",
                        int(observed.observed_response_count),
                        0,
                        0,
                        0,
                        0,
                        0,
                    )
                    snapshot, candidate_count = await self._collect_candidates(
                        run_id=run_id,
                        page=page,
                        shop=shop,
                        observed=observed,
                        first_page=first_page,
                        first_page_baseline=baseline,
                    )
                    samples = await self._compare_page_evidence(
                        run_id,
                        page,
                        snapshot,
                        observed_response_count=int(observed.observed_response_count),
                        candidate_count=candidate_count,
                    )
                    evaluation = evaluate_contract(samples, self.REQUESTED_SAMPLES)
                    self.repository.update_progress(
                        run_id,
                        "finalizing",
                        int(observed.observed_response_count),
                        candidate_count,
                        evaluation.valid_sample_count,
                        evaluation.matched_count,
                        evaluation.mismatch_count,
                        evaluation.missing_count,
                    )
        except asyncio.CancelledError:
            if run_id is not None:
                self._record_cancellation(run_id)
            raise
        except BaseException as error:
            if run_id is None:
                rejection = ErrorContractDiscoveryRejected(
                    "error contract discovery could not start safely"
                )
                if not started.done():
                    started.set_exception(rejection)
                return
            diagnostic = (
                error.diagnostic if isinstance(error, WriteRequestBlocked) else None
            )
            self._record_failure(
                run_id,
                self._safe_error_type(error),
                self._safe_message(error),
                blocked_request_method=(
                    diagnostic.method if diagnostic is not None else None
                ),
                blocked_request_path=(
                    diagnostic.path if diagnostic is not None else None
                ),
            )
            raise ErrorContractDiscoveryFailed("error contract discovery failed") from error
        assert run_id is not None
        assert evaluation is not None
        try:
            self.repository.complete(
                run_id,
                samples,
                evaluation,
                observed_response_count=int(buffer.observed_response_count),
                candidate_count=candidate_count,
            )
        except asyncio.CancelledError:
            self._record_cancellation(run_id)
            raise
        except BaseException as error:
            self._record_failure(run_id, type(error).__name__, self._safe_message(error))
            raise ErrorContractDiscoveryFailed("error contract discovery failed") from error

    async def cancel_active(self) -> None:
        tasks = tuple(self._tasks.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self) -> None:
        await self.cancel_active()

    def _consume_task(self, run_id: int, task: asyncio.Task[None]) -> None:
        if self._tasks.get(run_id) is task:
            self._tasks.pop(run_id, None)
        if not task.cancelled():
            task.exception()

    def get(self, run_id: int) -> dict[str, object]:
        return self.repository.get(run_id)

    def recover_interrupted(self) -> int:
        return self.repository.recover_interrupted()

    def _preflight_target(self, target: ScanTarget) -> tuple[Account, Shop]:
        if target != self.FIXED_TARGET:
            raise ErrorContractDiscoveryRejected(
                "error contract discovery is restricted to account 1 shop 1"
            )
        try:
            account = self.accounts.get_account(target.account_id)
            shop = self.accounts.get_shop(target.shop_id)
        except KeyError as error:
            raise ErrorContractDiscoveryRejected(
                "error contract discovery target was not found"
            ) from error
        if (
            account.id != target.account_id
            or shop.id != target.shop_id
            or not account.enabled
            or not shop.enabled
            or shop.account_id != account.id
        ):
            raise ErrorContractDiscoveryRejected(
                "error contract discovery target is not an enabled account-shop pair"
            )
        return account, shop

    async def _collect_candidates(
        self,
        *,
        run_id: int,
        page: object,
        shop: Shop,
        observed: Any,
        first_page: tuple[ResponseCandidate, ...],
        first_page_baseline: int,
    ) -> tuple[tuple[ResponseCandidate, ...], int]:
        unique: list[ResponseCandidate] = []
        seen: set[tuple[int, str, str]] = set()
        page_signatures: set[str] = set()
        candidate_count = 0

        def accept_page(values: tuple[ResponseCandidate, ...]) -> None:
            nonlocal candidate_count
            for value in values:
                key = (shop.id, value.item_id, normalize_error_text(value.error_text))
                if key in seen:
                    continue
                seen.add(key)
                if len(unique) < self.REQUESTED_SAMPLES:
                    unique.append(value)
            candidate_count = len(unique)

            self.repository.update_progress(
                run_id,
                "filtering",
                int(observed.observed_response_count),
                candidate_count,
                0,
                0,
                0,
                0,
            )

        accept_page(first_page)
        if len(unique) >= self.REQUESTED_SAMPLES:
            return tuple(unique), candidate_count
        await self._record_page_signature(
            page, page_signatures, first_page_baseline
        )
        for _ in range(self.MAX_PAGE_ACTIONS):
            if len(unique) >= self.REQUESTED_SAMPLES:
                return tuple(unique), candidate_count
            baseline = int(observed.arrival_watermark)
            advanced = await self.list_navigator.advance(page)
            if not advanced:
                return tuple(unique), candidate_count
            values = await self._wait_and_drain(observed, baseline)
            await self._record_page_signature(page, page_signatures, baseline)
            accept_page(values)
        if len(unique) < self.REQUESTED_SAMPLES:
            raise _DiscoveryInvariantError("seller list page-action limit was reached")
        return tuple(unique), candidate_count

    async def _record_page_signature(
        self, page: object, seen: set[str], baseline: int
    ) -> None:
        reader = getattr(self.list_navigator, "page_signature", None)
        if reader is None:
            raise _DiscoveryInvariantError("seller list stable identity is unavailable")
        value = reader(page, after_sequence=baseline)
        if inspect.isawaitable(value):
            value = await value
        if not isinstance(value, str):
            raise _DiscoveryInvariantError("seller list stable identity is unavailable")
        signature = normalize_error_text(value)
        if not signature:
            raise _DiscoveryInvariantError("seller list stable identity is unavailable")
        if signature in seen:
            raise _DiscoveryInvariantError("seller list repeated a stable page identity")
        seen.add(signature)

    async def _wait_and_drain(
        self, observed: Any, baseline: int
    ) -> tuple[ResponseCandidate, ...]:
        last_arrival_watermark = -1
        for attempt in range(self.response_wait_attempts):
            arrival_watermark = int(observed.arrival_watermark)
            arrived_count = int(observed.arrived_response_count_after(baseline))
            settled_count = int(observed.settled_response_count_after(baseline))
            observed_count = int(observed.observed_response_count_after(baseline))
            if (
                observed_count > 0
                and settled_count >= arrived_count
                and arrival_watermark == last_arrival_watermark
            ):
                return tuple(
                    observed.drain_new_candidates(after_sequence=baseline)
                )
            last_arrival_watermark = arrival_watermark
            if attempt + 1 < self.response_wait_attempts:
                await self.sleep(self.response_wait_interval_seconds)
        raise _DiscoveryInvariantError("seller list response observation timed out")

    async def _compare_page_evidence(
        self,
        run_id: int,
        page: object,
        snapshot: tuple[ResponseCandidate, ...],
        *,
        observed_response_count: int,
        candidate_count: int,
    ) -> tuple[DiscoverySample, ...]:
        samples: list[DiscoverySample] = []
        for order, candidate in enumerate(snapshot, start=1):
            evidence = await self.page_reader.read(page, candidate)
            if (
                evidence.item_id != candidate.item_id
                or evidence.offer_id != candidate.offer_id
            ):
                raise _DiscoveryInvariantError("seller page evidence identity changed")
            interface_text = normalize_error_text(candidate.error_text)
            visible_values: list[str] = []
            visible_seen: set[str] = set()
            for text in evidence.visible_error_texts:
                normalized = normalize_error_text(text)
                if normalized and normalized not in visible_seen:
                    visible_seen.add(normalized)
                    visible_values.append(normalized)
            visible = tuple(visible_values)
            if interface_text in visible:
                result = ComparisonResult.MATCHED
                page_text: str | None = interface_text
            elif not visible:
                result = ComparisonResult.PAGE_MISSING
                page_text = None
            else:
                result = ComparisonResult.MISMATCH
                page_text = "\n".join(visible)
            samples.append(
                DiscoverySample(
                    sample_order=order,
                    item_id=candidate.item_id,
                    offer_id=candidate.offer_id,
                    response_method=candidate.response_method,
                    response_path=candidate.response_path,
                    response_field_path=candidate.response_field_path,
                    interface_error_text=interface_text,
                    page_error_text=page_text,
                    comparison_result=result,
                    error_code=candidate.error_code,
                    attribute_id=candidate.attribute_id,
                    error_field=candidate.error_field,
                )
            )
            evaluation = evaluate_contract(samples, self.REQUESTED_SAMPLES)
            self.repository.update_progress(
                run_id,
                "page_comparison",
                observed_response_count,
                candidate_count,
                evaluation.valid_sample_count,
                evaluation.matched_count,
                evaluation.mismatch_count,
                evaluation.missing_count,
            )
        return tuple(samples)

    @staticmethod
    def _verify_seller_page(page: object) -> None:
        try:
            parsed = urlsplit(str(page.url))  # type: ignore[attr-defined]
            trusted_origin = (
                parsed.scheme == "https"
                and parsed.hostname == "seller.ozon.ru"
                and parsed.port in (None, 443)
                and parsed.username is None
                and parsed.password is None
            )
        except (AttributeError, TypeError, ValueError):
            trusted_origin = False
        if not trusted_origin:
            raise _DiscoveryInvariantError("seller page origin is not trusted")

    async def _verify_seller_page_language(self, page: object) -> None:
        language = await page.locator("html").get_attribute("lang")  # type: ignore[attr-defined]
        if language != "zh-Hans":
            raise _DiscoveryInvariantError("seller page language is not zh-Hans")

    def _record_failure(
        self,
        run_id: int,
        error_type: str,
        message: str,
        *,
        blocked_request_method: object = None,
        blocked_request_path: object = None,
    ) -> None:
        try:
            self.repository.fail(
                run_id,
                error_type[:128],
                str(self.redact(message)),
                blocked_request_method=blocked_request_method,
                blocked_request_path=blocked_request_path,
            )
        except BaseException as error:
            raise ErrorContractDiscoveryFailed(
                "error contract discovery could not record failure"
            ) from error

    def _record_cancellation(self, run_id: int) -> None:
        try:
            self.repository.fail(
                run_id,
                "CancelledError",
                str(self.redact("discovery cancelled")),
            )
        except BaseException:
            pass

    @staticmethod
    def _safe_message(error: BaseException) -> str:
        if isinstance(error, WriteRequestBlocked):
            return "seller write request was blocked"
        if isinstance(error, _DiscoveryInvariantError):
            return str(error)
        module = type(error).__module__
        if module.startswith("ozon_repair."):
            return str(error)
        return "error contract discovery dependency failed"

    @staticmethod
    def _safe_error_type(error: BaseException) -> str:
        if isinstance(error, WriteRequestBlocked):
            return "write_request_blocked"
        return type(error).__name__
