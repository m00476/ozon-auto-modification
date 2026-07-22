"""One-shot live UI diagnostic for discovering the current Ozon write contract."""

import asyncio
import inspect
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ozon_repair.repair.contract_observer import (
    ContractSample,
    RealContractObserver,
)
from ozon_repair.repair.diagnostic_acceptance import (
    ContractAcknowledgements,
    contract_acknowledgements,
)
from ozon_repair.repair.input_evidence import InputStabilityFailed, InputTrace
from ozon_repair.repair.worker import (
    ConcurrentEdit,
    InvalidTitle,
    PageChanged,
    PreclickPageChanged,
    SubmissionResult,
)


class RealSubmissionOutcomeUnknown(RuntimeError):
    """A live click occurred but remote state cannot be classified safely."""

    def __init__(self, message: str, *, evidence: dict[str, object]) -> None:
        super().__init__(message)
        self.evidence = evidence


@dataclass(frozen=True)
class ProductSnapshot:
    item_id: str
    offer_id: str
    title: str
    category: str
    price: str
    original_price: str
    length: str
    width: str
    height: str
    weight: str
    moderation: str


@dataclass(frozen=True)
class RealDiagnosticResult:
    before: ProductSnapshot
    after: ProductSnapshot
    contract: ContractSample
    changed_fields: tuple[str, ...]
    input_evidence: dict[str, object]


@dataclass(frozen=True)
class _RemoteReconciliation:
    after: ProductSnapshot | None
    acknowledgements: ContractAcknowledgements
    attempt_count: int
    read_failure_count: int
    elapsed_ms: int
    terminal_reason: str
    protected_changes: tuple[str, ...] = ()
    provisional_verified: bool = False
    cleanup_completed: bool = True


class ProductSnapshotReader:
    """Read the exact protected fields shown by the Seller edit page."""

    INPUT_NAMES = {
        "offer_id": "offerId",
        "title": "name",
        "category": "descriptionCategoryId",
        "price": "price",
        "original_price": "oldPrice",
        "length": "depth",
        "width": "width",
        "height": "height",
        "weight": "weight",
    }
    LABELS = {
        "offer_id": "货号",
        "title": "名称",
        "category": "类别和类型",
        "price": "您的价格",
        "original_price": "折扣前价格",
        "length": "包装长度，毫米",
        "width": "包装宽度，毫米",
        "height": "包装高度，毫米",
        "weight": "含包装重量，克",
    }

    async def read(self, page: Any, *, item_id: str) -> ProductSnapshot:
        if f"/products/{item_id}/" not in str(page.url):
            raise PageChanged("product page item does not match target")
        values: dict[str, str] = {}
        for field_name, label in self.LABELS.items():
            values[field_name] = await self._read_value(
                page,
                input_name=self.INPUT_NAMES[field_name],
                label=label,
            )
        body = await page.locator("body").inner_text()
        moderation = self._moderation(str(body))
        return ProductSnapshot(item_id=item_id, moderation=moderation, **values)

    @staticmethod
    async def _read_value(page: Any, *, input_name: str, label: str) -> str:
        locator = None
        try:
            candidate = page.locator(f'input[name="{input_name}"]')
            if await candidate.count() == 1:
                locator = candidate
        except Exception:
            locator = None
        try:
            if locator is None:
                locator = page.get_by_label(label, exact=True)
            await locator.wait_for(state="visible")
        except Exception as error:
            raise PageChanged(f"required product field is unavailable: {label}") from error
        for _ in range(50):
            try:
                value = await locator.input_value()
            except Exception:
                value = await locator.inner_text()
            normalized = str(value).strip()
            if normalized:
                return normalized
            await page.wait_for_timeout(100)
        raise PageChanged(f"required product field is empty: {label}")

    @staticmethod
    def _moderation(body: str) -> str:
        if any(marker in body for marker in ("审核中", "正在审核", "待审核")):
            return "under_review"
        if "发送进行审核" in body:
            return "before_submission"
        return "unknown"


CompanyVerifier = Callable[[str], None | Awaitable[None]]
EvidenceCallback = Callable[[dict[str, object]], None | Awaitable[None]]
ObserverFactory = Callable[[Any], RealContractObserver]


class RealTitleSubmitter:
    """Edit one title through live UI, click once, then reconcile remotely."""

    _PROTECTED_FIELDS = (
        "offer_id",
        "category",
        "price",
        "original_price",
        "length",
        "width",
        "height",
        "weight",
    )

    def __init__(
        self,
        *,
        page: Any,
        verify_company: CompanyVerifier,
        snapshot_reader: ProductSnapshotReader | Any | None = None,
        observer_factory: ObserverFactory = RealContractObserver,
        on_submission_started: EvidenceCallback | None = None,
        on_diagnostic_observed: EvidenceCallback | None = None,
        seller_base_url: str = "https://seller.ozon.ru",
        reconciliation_timeout_ms: int = 15_000,
        reconciliation_interval_ms: int = 1_000,
    ) -> None:
        if reconciliation_timeout_ms <= 0:
            raise ValueError("reconciliation_timeout_ms must be positive")
        if reconciliation_interval_ms <= 0:
            raise ValueError("reconciliation_interval_ms must be positive")
        if reconciliation_interval_ms > reconciliation_timeout_ms:
            raise ValueError(
                "reconciliation_interval_ms cannot exceed reconciliation_timeout_ms"
            )
        self._page = page
        self._verify_company = verify_company
        self._snapshot_reader = snapshot_reader or ProductSnapshotReader()
        self._observer_factory = observer_factory
        self._on_submission_started = on_submission_started
        self._on_diagnostic_observed = on_diagnostic_observed
        self._seller_base_url = seller_base_url.rstrip("/")
        self._reconciliation_timeout_ms = reconciliation_timeout_ms
        self._reconciliation_interval_ms = reconciliation_interval_ms

    async def submit(
        self,
        *,
        item_id: str,
        expected_old_name: str,
        new_name: str,
        company_id: str,
        offer_id: str = "CJB2731A3@#839",
    ) -> SubmissionResult:
        await self.run(
            item_id=item_id,
            offer_id=offer_id,
            expected_old_name=expected_old_name,
            new_name=new_name,
            company_id=company_id,
        )
        return SubmissionResult.ACCEPTED

    async def run(
        self,
        *,
        item_id: str,
        offer_id: str,
        expected_old_name: str,
        new_name: str,
        company_id: str,
    ) -> RealDiagnosticResult:
        await self._verify_target_company(company_id)
        edit_url = f"{self._seller_base_url}/app/products/{item_id}/edit/general-info"
        try:
            await self._page.goto(edit_url, wait_until="domcontentloaded")
            before = await self._snapshot_reader.read(self._page, item_id=item_id)
            self._validate_preflight(
                before,
                offer_id=offer_id,
                expected_old_name=expected_old_name,
                new_name=new_name,
            )
            name_input = self._page.get_by_label("名称", exact=True)
            await name_input.wait_for(state="visible")
            submit_button = self._page.get_by_role(
                "button",
                name=re.compile("发送进行审核"),
                exact=True,
            )
            await submit_button.wait_for(state="visible")
            if await submit_button.count() != 1:
                raise PageChanged("expected exactly one review submission action")
        except (TimeoutError, PlaywrightTimeoutError, PageChanged) as error:
            raise PreclickPageChanged(str(error)) from error

        observer = self._observer_factory(self._page)
        click_error: BaseException | None = None
        async with observer.observe() as contract:
            trace = InputTrace(original=expected_old_name, candidate=new_name)
            await name_input.click()
            await name_input.press("Control+A")
            await name_input.press("Backspace")
            trace.add(
                "after_clear",
                await name_input.input_value(),
                sample_index=0,
                consecutive_matches=0,
            )
            await name_input.press_sequentially(new_name, delay=20)
            trace.add(
                "after_typing",
                await name_input.input_value(),
                sample_index=0,
                consecutive_matches=0,
            )
            input_evidence = await self._wait_for_stable_value(
                name_input,
                trace=trace,
                item_id=item_id,
                offer_id=offer_id,
            )
            await self._notify(
                self._on_submission_started,
                {
                    "endpoint": "ui:发送进行审核",
                    "item_id": item_id,
                    "company_id": company_id,
                    "changed_paths": ["title"],
                    "click_count": 1,
                },
            )
            input_evidence["submit_clicked"] = True
            try:
                await submit_button.click()
            except Exception as error:
                click_error = error
            reconciliation = await self._reconcile_remote(
                edit_url=edit_url,
                before=before,
                new_name=new_name,
                item_id=item_id,
                contract=contract,
            )

        final_acknowledgements = contract_acknowledgements(
            contract.events,
            item_id=item_id,
        )
        final_terminal_reason = reconciliation.terminal_reason
        if reconciliation.provisional_verified:
            if not final_acknowledgements.accepted:
                final_terminal_reason = "required_acknowledgements_missing"
            elif not contract.observation_complete or not reconciliation.cleanup_completed:
                final_terminal_reason = "remote_state_incomplete"
            else:
                final_terminal_reason = "verified"
        elif (
            final_terminal_reason == "required_acknowledgements_missing"
            and final_acknowledgements.accepted
        ):
            final_terminal_reason = "remote_state_incomplete"
        reconciliation = replace(
            reconciliation,
            acknowledgements=final_acknowledgements,
            terminal_reason=final_terminal_reason,
        )

        evidence = self._evidence(
            before=before,
            after=reconciliation.after,
            contract=contract,
            item_id=item_id,
            offer_id=offer_id,
            company_id=company_id,
            outcome="accepted",
            input_evidence=input_evidence,
        )
        changed_fields: tuple[str, ...] = ()
        verification = evidence["verification"]
        assert isinstance(verification, dict)
        verification.update(
            {
                "attempt_count": reconciliation.attempt_count,
                "read_failure_count": reconciliation.read_failure_count,
                "elapsed_ms": reconciliation.elapsed_ms,
                "terminal_reason": reconciliation.terminal_reason,
                "acknowledgements": asdict(reconciliation.acknowledgements),
            }
        )
        if reconciliation.after is not None:
            changed_fields = self._changed_fields(before, reconciliation.after)
            verification["changed_fields"] = list(changed_fields)

        terminal_messages = {
            "remote_state_unreadable": "remote product state could not be read",
            "remote_title_not_updated": "remote title was not updated",
            "required_acknowledgements_missing": (
                "required submission acknowledgements were not observed"
            ),
            "protected_fields_changed": (
                "protected fields changed after title submission"
            ),
            "unexpected_remote_title": "unexpected remote title after submission",
            "remote_state_incomplete": "remote submission state remained incomplete",
        }
        if reconciliation.terminal_reason != "verified":
            await self._raise_uncertain(
                terminal_messages[reconciliation.terminal_reason],
                evidence=evidence,
                cause=click_error,
            )
        assert reconciliation.after is not None
        await self._notify(self._on_diagnostic_observed, evidence)
        return RealDiagnosticResult(
            before,
            reconciliation.after,
            contract,
            changed_fields,
            input_evidence,
        )

    async def _reconcile_remote(
        self,
        *,
        edit_url: str,
        before: ProductSnapshot,
        new_name: str,
        item_id: str,
        contract: ContractSample,
    ) -> _RemoteReconciliation:
        started_at = time.monotonic()
        deadline = started_at + self._reconciliation_timeout_ms / 1_000
        contract.set_deadline(deadline)
        max_attempts = max(
            1,
            math.ceil(
                self._reconciliation_timeout_ms / self._reconciliation_interval_ms
            ),
        )
        verification_page = None
        after: ProductSnapshot | None = None
        acknowledgements = contract_acknowledgements(
            contract.events,
            item_id=item_id,
        )
        attempt_count = 0
        read_failure_count = 0
        terminal_reason = ""
        protected_changes: tuple[str, ...] = ()
        read_attempt_in_progress = False
        logical_wait_remaining_ms = self._reconciliation_timeout_ms
        timeout = asyncio.timeout(self._reconciliation_timeout_ms / 1_000)
        primary_error = False
        cleanup_completed = True
        timed_out = False

        try:
            try:
                async with timeout:
                    try:
                        verification_page = await self._page.context.new_page()
                    except (PageChanged, PlaywrightError):
                        verification_page = None
                    if verification_page is not None:
                        for _ in range(max_attempts):
                            attempt_count += 1
                            read_attempt_in_progress = True
                            try:
                                await verification_page.goto(
                                    edit_url,
                                    wait_until="domcontentloaded",
                                )
                                current = await self._snapshot_reader.read(
                                    verification_page,
                                    item_id=item_id,
                                )
                            except (PageChanged, PlaywrightError):
                                read_failure_count += 1
                                read_attempt_in_progress = False
                            else:
                                read_attempt_in_progress = False
                                after = current
                                protected_changes = tuple(
                                    field_name
                                    for field_name in self._PROTECTED_FIELDS
                                    if getattr(before, field_name)
                                    != getattr(current, field_name)
                                )
                                if protected_changes:
                                    terminal_reason = "protected_fields_changed"
                                    break
                                if current.title not in {before.title, new_name}:
                                    terminal_reason = "unexpected_remote_title"
                                    break
                            acknowledgements = contract_acknowledgements(
                                contract.events,
                                item_id=item_id,
                            )
                            if (
                                after is not None
                                and after.title == new_name
                                and acknowledgements.accepted
                            ):
                                terminal_reason = "verified"
                                break
                            wait_ms = 0
                            if time.monotonic() < deadline:
                                wait_ms = min(
                                    self._reconciliation_interval_ms,
                                    logical_wait_remaining_ms,
                                )
                            if wait_ms > 0:
                                logical_wait_remaining_ms -= wait_ms
                                try:
                                    await verification_page.wait_for_timeout(
                                        wait_ms
                                    )
                                except (PageChanged, PlaywrightError):
                                    await asyncio.sleep(wait_ms / 1_000)
                                acknowledgements = contract_acknowledgements(
                                    contract.events,
                                    item_id=item_id,
                                )
                                if (
                                    after is not None
                                    and after.title == new_name
                                    and acknowledgements.accepted
                                ):
                                    terminal_reason = "verified"
                                    break
            except TimeoutError:
                if not timeout.expired():
                    raise
                timed_out = True
                if read_attempt_in_progress:
                    read_failure_count += 1
                    read_attempt_in_progress = False

            if not timed_out:
                acknowledgements = contract_acknowledgements(
                    contract.events,
                    item_id=item_id,
                )
            if not terminal_reason:
                if after is None:
                    terminal_reason = "remote_state_unreadable"
                elif after.title == new_name:
                    if acknowledgements.accepted:
                        terminal_reason = "verified"
                    else:
                        terminal_reason = "required_acknowledgements_missing"
                elif after.title == before.title:
                    terminal_reason = "remote_title_not_updated"
                else:
                    terminal_reason = "remote_state_incomplete"
        except BaseException:
            primary_error = True
            raise
        finally:
            if verification_page is not None:
                cleanup_completed = await self._close_verification_page(
                    verification_page,
                    deadline=deadline,
                    cancel_immediately=primary_error,
                )

        provisional_verified = terminal_reason == "verified"
        if provisional_verified and not cleanup_completed:
            terminal_reason = "remote_state_incomplete"

        return _RemoteReconciliation(
            after=after,
            acknowledgements=acknowledgements,
            attempt_count=attempt_count,
            read_failure_count=read_failure_count,
            elapsed_ms=max(0, int((time.monotonic() - started_at) * 1_000)),
            terminal_reason=terminal_reason,
            protected_changes=protected_changes,
            provisional_verified=provisional_verified,
            cleanup_completed=cleanup_completed,
        )

    @staticmethod
    async def _close_verification_page(
        verification_page: Any,
        *,
        deadline: float,
        cancel_immediately: bool,
    ) -> bool:
        cleanup_task = asyncio.create_task(
            verification_page.close(),
            name="verification-page-close",
        )
        if cancel_immediately:
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError:
                cleanup_task.cancel()
                cleanup_task.add_done_callback(
                    RealTitleSubmitter._consume_task_result
                )
                raise
            if cleanup_task.done():
                return RealTitleSubmitter._task_succeeded(cleanup_task)
            cleanup_task.cancel()
            cleanup_task.add_done_callback(
                RealTitleSubmitter._consume_task_result
            )
            return False

        remaining_seconds = max(0.0, deadline - time.monotonic())
        if remaining_seconds <= 0:
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError:
                cleanup_task.cancel()
                cleanup_task.add_done_callback(
                    RealTitleSubmitter._consume_task_result
                )
                raise
            if cleanup_task.done():
                return RealTitleSubmitter._task_succeeded(cleanup_task)
            cleanup_task.cancel()
            cleanup_task.add_done_callback(
                RealTitleSubmitter._consume_task_result
            )
            return False
        try:
            done, _ = await asyncio.wait(
                {cleanup_task},
                timeout=remaining_seconds,
            )
        except asyncio.CancelledError:
            cleanup_task.cancel()
            cleanup_task.add_done_callback(
                RealTitleSubmitter._consume_task_result
            )
            raise
        if cleanup_task in done:
            return RealTitleSubmitter._task_succeeded(cleanup_task)
        cleanup_task.cancel()
        cleanup_task.add_done_callback(
            RealTitleSubmitter._consume_task_result
        )
        return False

    @staticmethod
    def _task_succeeded(task: asyncio.Task[Any]) -> bool:
        if task.cancelled():
            return False
        try:
            return task.exception() is None
        except BaseException:
            return False

    @staticmethod
    def _consume_task_result(task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        try:
            task.exception()
        except BaseException:
            return

    @staticmethod
    def _validate_preflight(
        before: ProductSnapshot,
        *,
        offer_id: str,
        expected_old_name: str,
        new_name: str,
    ) -> None:
        if before.offer_id != offer_id:
            raise PageChanged("product offer does not match target")
        if before.title != expected_old_name:
            raise ConcurrentEdit("product title changed before live diagnostic")
        normalized = new_name.strip()
        if not normalized:
            raise InvalidTitle("title is empty")
        if normalized != new_name:
            raise InvalidTitle("title has surrounding whitespace")

    async def _wait_for_stable_value(
        self,
        name_input: Any,
        *,
        trace: InputTrace,
        item_id: str,
        offer_id: str,
    ) -> dict[str, object]:
        stable = 0
        for sample_index in range(1, 101):
            value = await name_input.input_value()
            if value == trace.candidate:
                stable += 1
            else:
                stable = 0
            trace.add(
                "stability_sample",
                value,
                sample_index=sample_index,
                consecutive_matches=stable,
            )
            if stable == trace.required_consecutive_matches:
                return trace.evidence(
                    item_id=item_id,
                    offer_id=offer_id,
                    submit_clicked=False,
                    failure_reason=None,
                )
            await self._page.wait_for_timeout(100)
        message = "edited title did not remain stable before submission"
        raise InputStabilityFailed(
            message,
            evidence=trace.evidence(
                item_id=item_id,
                offer_id=offer_id,
                submit_clicked=False,
                failure_reason=message,
            ),
        )

    async def _verify_target_company(self, company_id: str) -> None:
        result = self._verify_company(company_id)
        if inspect.isawaitable(result):
            await result

    async def _raise_uncertain(
        self,
        message: str,
        *,
        evidence: dict[str, object],
        cause: BaseException | None,
    ) -> None:
        evidence["outcome"] = "uncertain"
        await self._notify(self._on_diagnostic_observed, evidence)
        error = RealSubmissionOutcomeUnknown(message, evidence=evidence)
        if cause is not None:
            raise error from cause
        raise error

    @staticmethod
    def _changed_fields(
        before: ProductSnapshot, after: ProductSnapshot
    ) -> tuple[str, ...]:
        return tuple(sorted(
            field_name
            for field_name in ProductSnapshot.__dataclass_fields__
            if getattr(before, field_name) != getattr(after, field_name)
        ))

    @staticmethod
    def _evidence(
        *,
        before: ProductSnapshot,
        after: ProductSnapshot | None,
        contract: ContractSample,
        item_id: str,
        offer_id: str,
        company_id: str,
        outcome: str,
        input_evidence: dict[str, object],
    ) -> dict[str, object]:
        verification: dict[str, object] = {"before": asdict(before)}
        if after is not None:
            verification["after"] = asdict(after)
        return {
            "target": {
                "item_id": item_id,
                "offer_id": offer_id,
                "company_id": company_id,
            },
            "click_count": 1,
            "outcome": outcome,
            "preclick_input": input_evidence,
            "contract": contract.to_evidence(),
            "verification": verification,
        }

    @staticmethod
    async def _notify(
        callback: EvidenceCallback | None,
        evidence: dict[str, object],
    ) -> None:
        if callback is None:
            return
        result = callback(evidence)
        if inspect.isawaitable(result):
            await result
