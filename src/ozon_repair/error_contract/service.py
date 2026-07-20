"""Fail-closed orchestration for read-only Seller error-contract discovery."""

import asyncio
import inspect
import math
import re
from collections.abc import Awaitable, Callable
from typing import Any, ClassVar, Protocol
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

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
from ozon_repair.security.redaction import redact as redact_value


class ErrorContractDiscoveryRejected(RuntimeError):
    """A preflight check rejected discovery before a run was started."""


class ErrorContractDiscoveryFailed(RuntimeError):
    """A started discovery run was safely terminalized as failed."""


class AccountReader(Protocol):
    def get_account(self, account_id: int) -> Account: ...

    def get_shop(self, shop_id: int) -> Shop: ...


class ErrorContractRepositoryLike(Protocol):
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

    def fail(self, run_id: int, error_type: str, error_message: str) -> None: ...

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

    async def page_signature(self, page: object) -> str | None: ...


class ListPageIdentityReader(Protocol):
    async def read(self, page: object) -> tuple[tuple[str, str], ...]: ...


_NEXT_PAGE = re.compile(r"^(?:下一页|Следующая|Next)$", re.IGNORECASE)
_PAGINATION_KEYS = frozenset({"cursor", "offset", "page"})


class SellerErrorListNavigator:
    """Click one uniquely visible, enabled semantic next-page button."""

    def __init__(self, identity_reader: ListPageIdentityReader | None = None) -> None:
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

    async def page_signature(self, page: object) -> str | None:
        """Read a stable identity without using title-error candidate evidence."""

        normalized_url, has_pagination_identity = self._normalized_list_url(
            str(page.url)  # type: ignore[attr-defined]
        )
        identities: list[tuple[str, str]] = []
        if self._identity_reader is not None:
            raw_identities = await self._identity_reader.read(page)
            for raw_item_id, raw_offer_id in raw_identities:
                item_id = normalize_error_text(str(raw_item_id))
                offer_id = normalize_error_text(str(raw_offer_id))
                if not item_id or not offer_id:
                    raise RuntimeError("seller list stable identity is unavailable")
                identities.append((item_id, offer_id))
        if not identities and not has_pagination_identity:
            raise RuntimeError("seller list stable identity is unavailable")
        encoded = "".join(
            f"|{quote(item_id, safe='')}:{quote(offer_id, safe='')}"
            for item_id, offer_id in sorted(identities)
        )
        return f"{normalized_url}{encoded}"

    @staticmethod
    def _normalized_list_url(url: str) -> tuple[str, bool]:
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
            query = sorted(parse_qsl(parsed.query, keep_blank_values=True))
        except (TypeError, ValueError):
            raise RuntimeError("seller list stable identity is unavailable") from None
        has_pagination_identity = any(
            key.casefold() in _PAGINATION_KEYS and bool(value.strip())
            for key, value in query
        )
        normalized_url = urlunsplit(
            ("https", "seller.ozon.ru", parsed.path, urlencode(query), "")
        )
        return normalized_url, has_pagination_identity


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
        self.list_navigator = list_navigator or SellerErrorListNavigator()
        self.sleep = sleep
        self.redact = redact or (lambda value: str(redact_value(value)))
        self.response_wait_attempts = response_wait_attempts
        self.response_wait_interval_seconds = float(response_wait_interval_seconds)

    async def discover(self, target: ScanTarget) -> dict[str, object]:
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
                    baseline = int(observed.arrival_watermark)
                    observed_company = await self.company_observer.observe(page)
                    verify_company(
                        expected=shop.company_id,
                        observed=observed_company,
                    )
                    self._verify_seller_page(page)
                    await self._verify_seller_page_language(page)
                    first_page = await self._wait_and_drain(observed, baseline)
                    snapshot, candidate_count = await self._collect_candidates(
                        page=page,
                        shop=shop,
                        observed=observed,
                        first_page=first_page,
                    )
                    samples = await self._compare_page_evidence(page, snapshot)
                    evaluation = evaluate_contract(samples, self.REQUESTED_SAMPLES)
        except asyncio.CancelledError:
            if run_id is not None:
                self._record_cancellation(run_id)
            raise
        except BaseException as error:
            if run_id is None:
                raise ErrorContractDiscoveryRejected(
                    "error contract discovery could not start safely"
                ) from error
            self._record_failure(
                run_id,
                self._safe_error_type(error),
                self._safe_message(error),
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
        return self.repository.get(run_id)

    def get(self, run_id: int) -> dict[str, object]:
        return self.repository.get(run_id)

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
        page: object,
        shop: Shop,
        observed: Any,
        first_page: tuple[ResponseCandidate, ...],
    ) -> tuple[tuple[ResponseCandidate, ...], int]:
        unique: list[ResponseCandidate] = []
        seen: set[tuple[int, str, str]] = set()
        page_signatures: set[str] = set()
        candidate_count = 0

        def accept_page(values: tuple[ResponseCandidate, ...]) -> None:
            nonlocal candidate_count
            candidate_count += len(values)
            for value in values:
                key = (shop.id, value.item_id, normalize_error_text(value.error_text))
                if key in seen:
                    continue
                seen.add(key)
                if len(unique) < self.REQUESTED_SAMPLES:
                    unique.append(value)

        await self._record_page_signature(page, page_signatures)
        accept_page(first_page)
        for _ in range(self.MAX_PAGE_ACTIONS):
            if len(unique) >= self.REQUESTED_SAMPLES:
                return tuple(unique), candidate_count
            baseline = int(observed.arrival_watermark)
            advanced = await self.list_navigator.advance(page)
            if not advanced:
                return tuple(unique), candidate_count
            values = await self._wait_and_drain(observed, baseline)
            await self._record_page_signature(page, page_signatures)
            accept_page(values)
        if len(unique) < self.REQUESTED_SAMPLES:
            raise _DiscoveryInvariantError("seller list page-action limit was reached")
        return tuple(unique), candidate_count

    async def _record_page_signature(
        self, page: object, seen: set[str]
    ) -> None:
        reader = getattr(self.list_navigator, "page_signature", None)
        if reader is None:
            raise _DiscoveryInvariantError("seller list stable identity is unavailable")
        value = reader(page)
        if inspect.isawaitable(value):
            value = await value
        if value is None:
            raise _DiscoveryInvariantError("seller list stable identity is unavailable")
        signature = normalize_error_text(str(value))
        if not signature:
            raise _DiscoveryInvariantError("seller list stable identity is unavailable")
        if signature in seen:
            raise _DiscoveryInvariantError("seller list repeated a stable page identity")
        seen.add(signature)

    async def _wait_and_drain(
        self, observed: Any, baseline: int
    ) -> tuple[ResponseCandidate, ...]:
        candidates: list[ResponseCandidate] = []
        last_observed_count = -1
        for attempt in range(self.response_wait_attempts):
            observed_count = int(observed.observed_response_count_after(baseline))
            drained_count = int(observed.drained_response_count_after(baseline))
            if drained_count < observed_count:
                candidates.extend(
                    observed.drain_new_candidates(after_sequence=baseline)
                )
                observed_count = int(observed.observed_response_count_after(baseline))
                drained_count = int(observed.drained_response_count_after(baseline))
            if (
                observed_count > 0
                and drained_count >= observed_count
                and observed_count == last_observed_count
            ):
                return tuple(candidates)
            last_observed_count = observed_count
            if attempt + 1 < self.response_wait_attempts:
                await self.sleep(self.response_wait_interval_seconds)
        raise _DiscoveryInvariantError("seller list response observation timed out")

    async def _compare_page_evidence(
        self,
        page: object,
        snapshot: tuple[ResponseCandidate, ...],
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

    def _record_failure(self, run_id: int, error_type: str, message: str) -> None:
        try:
            self.repository.fail(run_id, error_type[:128], str(self.redact(message)))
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
