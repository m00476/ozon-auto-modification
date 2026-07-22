import asyncio
import gc
import time
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ozon_repair.repair.contract_observer import ContractEvent, ContractSample
from ozon_repair.repair.input_evidence import InputStabilityFailed
from ozon_repair.repair.real_diagnostic import (
    ProductSnapshot,
    ProductSnapshotReader,
    RealSubmissionOutcomeUnknown,
    RealTitleSubmitter,
)
from ozon_repair.repair.worker import PageChanged, PreclickPageChanged, SubmissionResult

OLD_TITLE = "Милый бант Котенок Карандаш Сумка Портативная"
TARGET = {
    "item_id": "5481494754",
    "offer_id": "CJB2731A3@#839",
    "expected_old_name": OLD_TITLE,
    "new_name": "Пеналы",
    "company_id": "3510821",
}


def snapshot(*, title: str = OLD_TITLE, moderation: str = "before_submission") -> ProductSnapshot:
    return ProductSnapshot(
        item_id="5481494754",
        offer_id="CJB2731A3@#839",
        title=title,
        category="文具 > 笔盒 > 铅笔盒",
        price="19,86",
        original_price="39,72",
        length="260",
        width="100",
        height="30",
        weight="165",
        moderation=moderation,
    )


class SnapshotReader:
    def __init__(self, *snapshots: ProductSnapshot) -> None:
        self.snapshots = list(snapshots)

    async def read(self, page, *, item_id: str) -> ProductSnapshot:  # type: ignore[no-untyped-def]
        assert page is not None
        result = self.snapshots.pop(0)
        assert result.item_id == item_id
        return result


class SequencedSnapshotReader:
    def __init__(self, *results: ProductSnapshot | Exception) -> None:
        self.results = list(results)

    async def read(self, page, *, item_id: str) -> ProductSnapshot:  # type: ignore[no-untyped-def]
        assert page is not None
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        assert result.item_id == item_id
        return result


class RepeatingSnapshotReader:
    def __init__(self, first: ProductSnapshot, repeated: ProductSnapshot) -> None:
        self.first = first
        self.repeated = repeated
        self.calls = 0

    async def read(self, page, *, item_id: str) -> ProductSnapshot:  # type: ignore[no-untyped-def]
        assert page is not None
        self.calls += 1
        result = self.first if self.calls == 1 else self.repeated
        assert result.item_id == item_id
        return result


class BlockingVerificationReader:
    def __init__(self, before: ProductSnapshot) -> None:
        self.before = before
        self.calls = 0
        self.verification_started = asyncio.Event()

    async def read(self, page, *, item_id: str) -> ProductSnapshot:  # type: ignore[no-untyped-def]
        assert page is not None
        self.calls += 1
        if self.calls == 1:
            return self.before
        self.verification_started.set()
        await asyncio.sleep(60)
        raise AssertionError("unreachable")


class NameInput:
    def __init__(self, page: "Page") -> None:
        self.page = page

    async def wait_for(self, *, state: str) -> None:
        assert state == "visible"

    async def input_value(self) -> str:
        if self.page.input_values:
            return self.page.input_values.pop(0)
        return self.page.title

    async def get_attribute(self, name: str) -> str | None:
        assert name == "maxlength"
        return "120"

    async def click(self) -> None:
        self.page.name_clicks += 1

    async def press(self, key: str) -> None:
        self.page.name_key_presses.append(key)
        if key == "Control+A":
            self.page.selection_all = True
        elif key == "Backspace" and self.page.selection_all:
            self.page.title = ""
            self.page.selection_all = False

    async def press_sequentially(self, value: str, *, delay: int) -> None:
        assert delay >= 0
        assert self.page.title == ""
        self.page.title = value
        self.page.name_typed.append(value)


class SubmitButton:
    def __init__(self, page: "Page") -> None:
        self.page = page

    async def wait_for(self, *, state: str) -> None:
        assert state == "visible"

    async def count(self) -> int:
        return self.page.submit_button_count

    async def click(self) -> None:
        self.page.submit_clicks += 1
        self.page.category_clicks += 0
        if self.page.submit_error is not None:
            raise self.page.submit_error


class Context:
    def __init__(self) -> None:
        self.verification_pages: list[Page] = []
        self.verification_wait_hook = None
        self.verification_wait_error: Exception | None = None
        self.verification_wait_blocks = False
        self.verification_wait_cancel_hook = None
        self.verification_close_error: Exception | None = None
        self.verification_close_hook = None
        self.verification_close_blocks = False
        self.verification_close_cancel_delay = 0.0
        self.verification_close_cancel_error: Exception | None = None
        self.new_page_error: Exception | None = None

    async def new_page(self) -> "Page":
        if self.new_page_error is not None:
            raise self.new_page_error
        page = Page(context=self)
        page.wait_hook = self.verification_wait_hook
        page.wait_error = self.verification_wait_error
        page.wait_blocks = self.verification_wait_blocks
        page.wait_cancel_hook = self.verification_wait_cancel_hook
        page.close_error = self.verification_close_error
        page.close_hook = self.verification_close_hook
        page.close_blocks = self.verification_close_blocks
        page.close_cancel_delay = self.verification_close_cancel_delay
        page.close_cancel_error = self.verification_close_cancel_error
        self.verification_pages.append(page)
        return page


class Page:
    def __init__(self, *, context: Context | None = None) -> None:
        self.context = context or Context()
        self.url = "about:blank"
        self.title = OLD_TITLE
        self.input_values: list[str] = []
        self.selection_all = False
        self.name_clicks = 0
        self.name_key_presses: list[str] = []
        self.name_typed: list[str] = []
        self.category_clicks = 0
        self.submit_clicks = 0
        self.submit_button_count = 1
        self.submit_error: Exception | None = None
        self.closed = False
        self.waits: list[int] = []
        self.goto_count = 0
        self.goto_error: Exception | None = None
        self.wait_hook = None
        self.wait_error: Exception | None = None
        self.wait_blocks = False
        self.wait_cancel_hook = None
        self.close_error: Exception | None = None
        self.close_hook = None
        self.close_blocks = False
        self.close_cancelled = False
        self.close_cancel_delay = 0.0
        self.close_cancel_error: Exception | None = None
        self.close_finished = False

    async def goto(self, url: str, *, wait_until: str) -> None:
        assert wait_until == "domcontentloaded"
        self.goto_count += 1
        if self.goto_error is not None:
            raise self.goto_error
        self.url = url

    def get_by_label(self, label: str, *, exact: bool) -> NameInput:
        assert label == "名称"
        assert exact is True
        return NameInput(self)

    def get_by_role(self, role: str, *, name, exact: bool) -> SubmitButton:  # type: ignore[no-untyped-def]
        assert role == "button"
        assert name.search("发送进行审核")
        assert exact is True
        return SubmitButton(self)

    async def wait_for_timeout(self, milliseconds: int) -> None:
        assert milliseconds >= 0
        self.waits.append(milliseconds)
        if self.wait_hook is not None:
            self.wait_hook()
        if self.wait_blocks:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                if self.wait_cancel_hook is not None:
                    self.wait_cancel_hook()
                raise
        if self.wait_error is not None:
            raise self.wait_error

    async def close(self) -> None:
        try:
            self.closed = True
            if self.close_hook is not None:
                self.close_hook()
            if self.close_blocks:
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    self.close_cancelled = True
                    if self.close_cancel_delay > 0:
                        await asyncio.sleep(self.close_cancel_delay)
                        if self.close_cancel_error is not None:
                            raise self.close_cancel_error
                        return
                    raise
            if self.close_error is not None:
                raise self.close_error
        finally:
            self.close_finished = True


class Observer:
    def __init__(self, page: Page, *, accepted_contract: bool = True) -> None:
        self.page = page
        self.sample = ContractSample(
            events=self._accepted_events() if accepted_contract else []
        )

    @staticmethod
    def _accepted_events() -> list[ContractEvent]:
        common = {
            "method": "POST",
            "safe_headers": {},
            "payload_kind": "object",
            "payload_keys": (),
        }
        return [
            ContractEvent(
                sequence=1,
                kind="request",
                path="/api/v1/item/update",
                status=None,
                title_paths=("name",),
                item_ids=("5481494754",),
                **common,
            ),
            ContractEvent(
                sequence=2,
                kind="request",
                path="/api/draft_storage/complete",
                status=None,
                title_paths=(),
                item_ids=(),
                **common,
            ),
            ContractEvent(
                sequence=3,
                kind="response",
                path="/api/v1/item/update",
                status=200,
                title_paths=(),
                item_ids=("5481494754",),
                **common,
            ),
            ContractEvent(
                sequence=4,
                kind="response",
                path="/api/draft_storage/complete",
                status=200,
                title_paths=(),
                item_ids=(),
                **common,
            ),
        ]

    @asynccontextmanager
    async def observe(self):  # type: ignore[no-untyped-def]
        try:
            yield self.sample
        finally:
            self.sample.freeze(observation_complete=True)


class DelayedAcknowledgementObserver(Observer):
    def __init__(self, page: Page) -> None:
        self.page = page
        self.sample = ContractSample(events=self._accepted_events()[:2])

    def add_acknowledgements(self) -> None:
        self.sample.events.extend(self._accepted_events()[2:])


async def verify_company(company_id: str) -> None:
    assert company_id == "3510821"


class FieldLocator:
    def __init__(self, value: str, *, text_only: bool = False) -> None:
        self.value = value
        self.text_only = text_only

    async def wait_for(self, *, state: str) -> None:
        assert state == "visible"

    async def input_value(self) -> str:
        if self.text_only:
            raise RuntimeError("not an input")
        return self.value

    async def inner_text(self) -> str:
        return self.value


class BodyLocator:
    def __init__(self, text: str) -> None:
        self.text = text

    async def inner_text(self) -> str:
        return self.text


class SemanticPage:
    def __init__(self) -> None:
        self.url = "https://seller.ozon.ru/app/products/5481494754/edit/general-info"
        self.fields = {
            "货号": "CJB2731A3@#839",
            "名称": "Пеналы",
            "类别和类型": "文具 > 笔盒 > 铅笔盒",
            "您的价格": "19,86",
            "折扣前价格": "39,72",
            "包装长度，毫米": "260",
            "包装宽度，毫米": "100",
            "包装高度，毫米": "30",
            "含包装重量，克": "165",
        }
        self.body = "商品编辑 审核中"

    def get_by_label(self, label: str, *, exact: bool) -> FieldLocator:
        assert exact is True
        if label not in self.fields:
            raise RuntimeError(label)
        return FieldLocator(self.fields[label], text_only=label == "类别和类型")

    def locator(self, selector: str) -> BodyLocator:
        assert selector == "body"
        return BodyLocator(self.body)


@pytest.mark.asyncio
async def test_snapshot_reader_reads_all_protected_fields_and_moderation() -> None:
    result = await ProductSnapshotReader().read(
        SemanticPage(), item_id="5481494754"
    )

    assert result == snapshot(title="Пеналы", moderation="under_review")


@pytest.mark.asyncio
async def test_snapshot_reader_fails_closed_when_required_field_is_missing() -> None:
    page = SemanticPage()
    del page.fields["含包装重量，克"]

    with pytest.raises(PageChanged, match="含包装重量"):
        await ProductSnapshotReader().read(page, item_id="5481494754")


@pytest.mark.asyncio
async def test_real_submitter_edits_then_clicks_exactly_once_without_tab() -> None:
    page = Page()
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title="Пеналы", moderation="under_review"),
        ),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
    )

    result = await submitter.run(**TARGET)

    assert result.after.title == "Пеналы"
    assert result.changed_fields == ("moderation", "title")
    assert page.name_clicks == 1
    assert page.name_key_presses == ["Control+A", "Backspace"]
    assert page.name_typed == ["Пеналы"]
    assert "Tab" not in page.name_key_presses
    assert page.category_clicks == 0
    assert page.submit_clicks == 1
    assert page.context.verification_pages[0].closed is True
    assert observed[0]["outcome"] == "accepted"
    assert result.input_evidence["submit_clicked"] is True
    assert result.input_evidence["samples"][-1]["consecutive_matches"] == 5


@pytest.mark.asyncio
async def test_remote_readback_retries_until_the_new_title_is_visible() -> None:
    page = Page()
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SequencedSnapshotReader(
            snapshot(),
            snapshot(),
            snapshot(),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
        ),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=3_000,
        reconciliation_interval_ms=1_000,
    )

    result = await submitter.run(**TARGET)

    verification = observed[0]["verification"]
    assert result.after.title == str(TARGET["new_name"])
    assert verification["attempt_count"] == 3
    assert verification["read_failure_count"] == 0
    assert verification["terminal_reason"] == "verified"
    assert isinstance(verification["elapsed_ms"], int)
    assert verification["elapsed_ms"] >= 0
    assert page.context.verification_pages[0].goto_count == 3
    assert page.context.verification_pages[0].waits == [1_000, 1_000]
    assert page.context.verification_pages[0].closed is True
    assert len(page.context.verification_pages) == 1
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_remote_readback_retries_after_a_transient_snapshot_failure() -> None:
    page = Page()
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SequencedSnapshotReader(
            snapshot(),
            PageChanged("verification page changed"),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
        ),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=3_000,
        reconciliation_interval_ms=1_000,
    )

    await submitter.run(**TARGET)

    verification = observed[0]["verification"]
    assert verification["attempt_count"] == 2
    assert verification["read_failure_count"] == 1
    assert verification["terminal_reason"] == "verified"
    assert len(page.context.verification_pages) == 1
    assert page.context.verification_pages[0].closed is True
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_remote_readback_waits_for_delayed_acknowledgements_after_title_update() -> None:
    page = Page()
    observer = DelayedAcknowledgementObserver(page)
    page.context.verification_wait_hook = observer.add_acknowledgements
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SequencedSnapshotReader(
            snapshot(),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
        ),
        observer_factory=lambda _: observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=3_000,
        reconciliation_interval_ms=1_000,
    )

    await submitter.run(**TARGET)

    verification = observed[0]["verification"]
    assert verification["attempt_count"] == 1
    assert verification["terminal_reason"] == "verified"
    assert page.submit_clicks == 1
    assert len(page.context.verification_pages) == 1
    assert page.context.verification_pages[0].closed is True


@pytest.mark.asyncio
async def test_remote_readback_rechecks_acknowledgements_after_the_final_wait() -> None:
    page = Page()
    observer = DelayedAcknowledgementObserver(page)
    page.context.verification_wait_hook = observer.add_acknowledgements
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
        ),
        observer_factory=lambda _: observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=1_000,
        reconciliation_interval_ms=1_000,
    )

    result = await submitter.run(**TARGET)

    verification = observed[0]["verification"]
    assert result.after.title == str(TARGET["new_name"])
    assert verification["attempt_count"] == 1
    assert verification["read_failure_count"] == 0
    assert verification["terminal_reason"] == "verified"
    assert page.context.verification_pages[0].waits == [1_000]
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_remote_readback_does_not_count_wait_failures_as_read_failures() -> None:
    page = Page()
    page.context.verification_wait_error = PlaywrightError("wait failed")
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=RepeatingSnapshotReader(
            snapshot(),
            snapshot(),
        ),
        observer_factory=Observer,
        reconciliation_timeout_ms=100,
        reconciliation_interval_ms=30,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown) as raised:
        await submitter.run(**TARGET)

    verification = raised.value.evidence["verification"]
    assert verification["attempt_count"] >= 1
    assert verification["read_failure_count"] == 0
    assert verification["terminal_reason"] == "remote_title_not_updated"
    assert 70 <= verification["elapsed_ms"] < 250
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_wait_failure_falls_back_to_real_time_and_observes_delayed_ack() -> None:
    page = Page()
    observer = DelayedAcknowledgementObserver(page)
    page.context.verification_wait_error = PlaywrightError("wait failed")
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=RepeatingSnapshotReader(
            snapshot(),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
        ),
        observer_factory=lambda _: observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=80,
        reconciliation_interval_ms=40,
    )

    async def add_acknowledgements_later() -> None:
        await asyncio.sleep(0.02)
        observer.add_acknowledgements()

    ack_task = asyncio.create_task(add_acknowledgements_later())
    try:
        result = await submitter.run(**TARGET)
    finally:
        await ack_task

    verification = observed[0]["verification"]
    assert result.after.title == str(TARGET["new_name"])
    assert verification["read_failure_count"] == 0
    assert verification["terminal_reason"] == "verified"
    assert 30 <= verification["elapsed_ms"] < 200
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_remote_readback_does_not_count_close_failures_as_read_failures() -> None:
    page = Page()
    page.context.verification_close_error = PlaywrightError("close failed")
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SequencedSnapshotReader(
            snapshot(),
            PageChanged("first read failed"),
            PageChanged("second read failed"),
        ),
        observer_factory=Observer,
        reconciliation_timeout_ms=2_000,
        reconciliation_interval_ms=1_000,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown) as raised:
        await submitter.run(**TARGET)

    verification = raised.value.evidence["verification"]
    assert verification["attempt_count"] == 2
    assert verification["read_failure_count"] == 2
    assert page.context.verification_pages[0].closed is True
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_remote_readback_close_failure_downgrades_verified_result() -> None:
    page = Page()
    page.context.verification_close_error = RuntimeError("close bug")
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
        ),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="incomplete"):
        await submitter.run(**TARGET)

    assert observed[0]["outcome"] == "uncertain"
    assert observed[0]["verification"]["terminal_reason"] == "remote_state_incomplete"
    assert observed[0]["verification"]["read_failure_count"] == 0
    assert page.context.verification_pages[0].closed is True
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_final_ack_before_timeout_survives_an_unexpected_close_failure() -> None:
    page = Page()
    observer = DelayedAcknowledgementObserver(page)
    page.context.verification_wait_hook = observer.add_acknowledgements
    page.context.verification_wait_blocks = True
    page.context.verification_close_error = RuntimeError("close bug")
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
        ),
        observer_factory=lambda _: observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=10,
        reconciliation_interval_ms=10,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="incomplete"):
        await submitter.run(**TARGET)

    assert observed[0]["outcome"] == "uncertain"
    assert observed[0]["verification"]["terminal_reason"] == "remote_state_incomplete"
    assert page.context.verification_pages[0].closed is True
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_provisional_verification_is_downgraded_by_final_invalid_ack() -> None:
    page = Page()
    observer = Observer(page)
    page.context.verification_close_hook = lambda: observer.sample.events.append(
        observer._accepted_events()[2]
    )
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
        ),
        observer_factory=lambda _: observer,
        on_diagnostic_observed=observed.append,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="acknowledgements"):
        await submitter.run(**TARGET)

    verification = observed[0]["verification"]
    assert verification["terminal_reason"] == "required_acknowledgements_missing"
    assert verification["acknowledgements"] == {
        "update_ack": False,
        "complete_ack": True,
    }
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_ack_added_during_cleanup_cannot_upgrade_an_expired_window() -> None:
    page = Page()
    observer = DelayedAcknowledgementObserver(page)
    page.context.verification_wait_blocks = True
    page.context.verification_close_hook = observer.add_acknowledgements
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
        ),
        observer_factory=lambda _: observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=20,
        reconciliation_interval_ms=20,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="incomplete"):
        await submitter.run(**TARGET)

    verification = observed[0]["verification"]
    assert verification["terminal_reason"] == "remote_state_incomplete"
    assert verification["acknowledgements"] == {
        "update_ack": True,
        "complete_ack": True,
    }
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_ack_added_by_timeout_cancellation_cannot_upgrade_result() -> None:
    page = Page()
    observer = DelayedAcknowledgementObserver(page)
    page.context.verification_wait_blocks = True
    page.context.verification_wait_cancel_hook = observer.add_acknowledgements
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
        ),
        observer_factory=lambda _: observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=20,
        reconciliation_interval_ms=20,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown):
        await submitter.run(**TARGET)

    verification = observed[0]["verification"]
    assert verification["terminal_reason"] != "verified"
    assert verification["acknowledgements"] == {
        "update_ack": True,
        "complete_ack": True,
    }
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_blocking_close_is_bounded_and_cannot_preserve_success() -> None:
    page = Page()
    page.context.verification_close_blocks = True
    page.context.verification_close_cancel_delay = 0.15
    page.context.verification_close_cancel_error = RuntimeError("late close failure")
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title=str(TARGET["new_name"]), moderation="under_review"),
        ),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=10,
        reconciliation_interval_ms=10,
    )

    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    unhandled: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
    try:
        started_at = time.monotonic()
        with pytest.raises(RealSubmissionOutcomeUnknown, match="incomplete"):
            await submitter.run(**TARGET)
        elapsed = time.monotonic() - started_at

        verification_page = page.context.verification_pages[0]
        verification = observed[0]["verification"]
        assert elapsed < 0.08
        assert verification["terminal_reason"] == "remote_state_incomplete"
        assert verification["elapsed_ms"] < 80
        await asyncio.sleep(0.2)
        assert verification_page.close_cancelled is True
        assert verification_page.close_finished is True
        assert unhandled == []
        assert page.submit_clicks == 1
    finally:
        loop.set_exception_handler(previous_handler)


@pytest.mark.asyncio
async def test_external_cancellation_is_not_overridden_by_close_failure() -> None:
    page = Page()
    page.context.verification_close_blocks = True
    page.context.verification_close_cancel_delay = 0.15
    page.context.verification_close_cancel_error = RuntimeError("late close failure")
    reader = BlockingVerificationReader(snapshot())
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=reader,
        observer_factory=Observer,
        reconciliation_timeout_ms=1_000,
        reconciliation_interval_ms=1_000,
    )

    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    unhandled: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
    try:
        task = asyncio.create_task(submitter.run(**TARGET))
        await asyncio.wait_for(reader.verification_started.wait(), timeout=0.2)
        cancelled_at = time.monotonic()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=0.2)

        assert (time.monotonic() - cancelled_at) < 0.08
        verification_page = page.context.verification_pages[0]
        assert verification_page.close_cancelled is True
        await asyncio.sleep(0.2)
        assert verification_page.close_finished is True
        assert unhandled == []
        assert page.submit_clicks == 1
    finally:
        loop.set_exception_handler(previous_handler)


@pytest.mark.asyncio
async def test_cancellation_during_cleanup_start_still_consumes_close_error() -> None:
    page = Page()
    page.close_error = RuntimeError("late close failure")

    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    unhandled: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
    try:
        async def close_with_scheduled_cancellation() -> bool:
            owner = asyncio.current_task()
            assert owner is not None
            loop.call_soon(owner.cancel)
            return await RealTitleSubmitter._close_verification_page(
                page,
                deadline=time.monotonic() - 1,
                cancel_immediately=False,
            )

        with pytest.raises(asyncio.CancelledError):
            await close_with_scheduled_cancellation()

        gc.collect()
        await asyncio.sleep(0.02)
        assert page.close_finished is True
        assert unhandled == []
    finally:
        loop.set_exception_handler(previous_handler)


@pytest.mark.asyncio
async def test_uncertain_result_is_not_overridden_by_close_failure() -> None:
    page = Page()
    page.context.verification_close_error = RuntimeError("close bug")
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=RepeatingSnapshotReader(snapshot(), snapshot()),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=20,
        reconciliation_interval_ms=20,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="not updated"):
        await submitter.run(**TARGET)

    assert observed[0]["outcome"] == "uncertain"
    assert observed[0]["verification"]["read_failure_count"] == 0
    assert page.context.verification_pages[0].closed is True
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_remote_readback_counts_a_read_cancelled_by_the_total_timeout() -> None:
    page = Page()
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=BlockingVerificationReader(snapshot()),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=10,
        reconciliation_interval_ms=10,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="could not be read"):
        await submitter.run(**TARGET)

    verification = observed[0]["verification"]
    assert verification["attempt_count"] == 1
    assert verification["read_failure_count"] == 1
    assert verification["terminal_reason"] == "remote_state_unreadable"
    assert page.context.verification_pages[0].closed is True
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_remote_readback_does_not_count_page_creation_as_a_read_failure() -> None:
    page = Page()
    page.context.new_page_error = PlaywrightError("new page failed")
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(snapshot()),
        observer_factory=Observer,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown) as raised:
        await submitter.run(**TARGET)

    verification = raised.value.evidence["verification"]
    assert verification["attempt_count"] == 0
    assert verification["read_failure_count"] == 0
    assert verification["terminal_reason"] == "remote_state_unreadable"
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_remote_readback_propagates_unexpected_reader_errors() -> None:
    page = Page()
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SequencedSnapshotReader(
            snapshot(),
            IndexError("reader bug"),
        ),
        observer_factory=Observer,
    )

    with pytest.raises(IndexError, match="reader bug"):
        await submitter.run(**TARGET)

    assert page.context.verification_pages[0].closed is True
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_remote_readback_stops_on_an_unexpected_remote_title() -> None:
    page = Page()
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SequencedSnapshotReader(
            snapshot(),
            snapshot(title="a third remote title", moderation="under_review"),
        ),
        observer_factory=Observer,
        reconciliation_timeout_ms=3_000,
        reconciliation_interval_ms=1_000,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="unexpected remote title") as raised:
        await submitter.run(**TARGET)

    verification = raised.value.evidence["verification"]
    assert verification["attempt_count"] == 1
    assert verification["terminal_reason"] == "unexpected_remote_title"
    assert page.context.verification_pages[0].waits == []
    assert page.context.verification_pages[0].closed is True
    assert len(page.context.verification_pages) == 1
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_remote_readback_reports_when_the_reconciliation_window_is_exhausted() -> None:
    page = Page()
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SequencedSnapshotReader(
            snapshot(),
            snapshot(),
            snapshot(),
            snapshot(),
        ),
        observer_factory=Observer,
        reconciliation_timeout_ms=3_000,
        reconciliation_interval_ms=1_000,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="not updated") as raised:
        await submitter.run(**TARGET)

    verification = raised.value.evidence["verification"]
    assert verification["attempt_count"] == 3
    assert verification["terminal_reason"] == "remote_title_not_updated"
    assert len(page.context.verification_pages) == 1
    assert page.context.verification_pages[0].closed is True
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_remote_readback_caps_non_integral_logical_wait_budget() -> None:
    page = Page()
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SequencedSnapshotReader(
            snapshot(),
            snapshot(),
            snapshot(),
        ),
        observer_factory=Observer,
        reconciliation_timeout_ms=1_500,
        reconciliation_interval_ms=1_000,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown):
        await submitter.run(**TARGET)

    assert page.context.verification_pages[0].waits == [1_000, 500]
    assert page.submit_clicks == 1


@pytest.mark.parametrize(
    ("reconciliation_timeout_ms", "reconciliation_interval_ms"),
    [(0, 1_000), (-1, 1_000), (15_000, 0), (15_000, -1), (500, 1_000)],
)
def test_remote_readback_rejects_invalid_reconciliation_settings(
    reconciliation_timeout_ms: int, reconciliation_interval_ms: int
) -> None:
    with pytest.raises(ValueError):
        RealTitleSubmitter(
            page=Page(),
            verify_company=verify_company,
            reconciliation_timeout_ms=reconciliation_timeout_ms,
            reconciliation_interval_ms=reconciliation_interval_ms,
        )


def test_remote_readback_accepts_equal_timeout_and_interval() -> None:
    RealTitleSubmitter(
        page=Page(),
        verify_company=verify_company,
        reconciliation_timeout_ms=1_000,
        reconciliation_interval_ms=1_000,
    )


@pytest.mark.asyncio
async def test_strong_acks_accept_when_moderation_text_is_not_explicit() -> None:
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=Page(),
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title="Пеналы", moderation="before_submission"),
        ),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
    )

    result = await submitter.run(**TARGET)

    assert result.after.title == "Пеналы"
    assert observed[0]["outcome"] == "accepted"
    assert observed[0]["verification"]["acknowledgements"] == {
        "update_ack": True,
        "complete_ack": True,
    }


@pytest.mark.asyncio
async def test_missing_contract_ack_is_uncertain_even_with_candidate_title() -> None:
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=Page(),
        verify_company=verify_company,
        snapshot_reader=RepeatingSnapshotReader(
            snapshot(),
            snapshot(title="Пеналы", moderation="under_review"),
        ),
        observer_factory=lambda page: Observer(page, accepted_contract=False),
        on_diagnostic_observed=observed.append,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="acknowledgements"):
        await submitter.run(**TARGET)

    assert observed[0]["outcome"] == "uncertain"


@pytest.mark.asyncio
async def test_unstable_controlled_title_stops_before_click_with_redacted_evidence() -> None:
    page = Page()
    page.input_values = ["", "Пеналы", *([OLD_TITLE] * 100)]
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(snapshot()),
        observer_factory=Observer,
    )

    with pytest.raises(InputStabilityFailed) as raised:
        await submitter.run(**TARGET)

    evidence = raised.value.evidence
    assert evidence["submit_clicked"] is False
    assert evidence["failure_reason"] == (
        "edited title did not remain stable before submission"
    )
    assert evidence["samples"][0]["stage"] == "after_clear"
    assert evidence["samples"][1]["stage"] == "after_typing"
    assert OLD_TITLE not in str(evidence)
    assert "Пеналы" not in str(evidence)
    assert page.submit_clicks == 0
    assert page.category_clicks == 0
    assert "Tab" not in page.name_key_presses


@pytest.mark.asyncio
async def test_submit_adapter_returns_submission_result_after_verified_run() -> None:
    submitter = RealTitleSubmitter(
        page=Page(),
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title="Пеналы", moderation="under_review"),
        ),
        observer_factory=Observer,
    )

    assert await submitter.submit(**TARGET) is SubmissionResult.ACCEPTED


@pytest.mark.asyncio
async def test_timeout_after_click_never_clicks_again() -> None:
    page = Page()
    page.submit_error = TimeoutError("result timeout")
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=RepeatingSnapshotReader(snapshot(), snapshot()),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="remote title was not updated"):
        await submitter.run(**TARGET)

    assert page.submit_clicks == 1
    assert observed[0]["outcome"] == "uncertain"


@pytest.mark.asyncio
async def test_protected_field_drift_is_uncertain_and_never_retried() -> None:
    page = Page()
    changed = replace(
        snapshot(title="Пеналы", moderation="under_review"),
        category="Different category",
    )
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(snapshot(), changed),
        observer_factory=Observer,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="protected fields changed"):
        await submitter.run(**TARGET)

    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_preflight_identity_mismatch_fails_before_edit_or_click() -> None:
    page = Page()
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(replace(snapshot(), offer_id="wrong-offer")),
        observer_factory=Observer,
    )

    with pytest.raises(PageChanged, match="offer does not match target"):
        await submitter.run(**TARGET)

    assert page.name_clicks == 0
    assert page.submit_clicks == 0


@pytest.mark.asyncio
async def test_preclick_navigation_timeout_is_normalized_before_submit_click() -> None:
    page = Page()
    page.goto_error = TimeoutError("edit page navigation timed out")
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(snapshot()),
        observer_factory=Observer,
    )

    with pytest.raises(PreclickPageChanged, match="navigation timed out"):
        await submitter.run(**TARGET)

    assert page.submit_clicks == 0


@pytest.mark.asyncio
async def test_preclick_navigation_playwright_timeout_is_normalized_before_submit_click() -> None:
    page = Page()
    page.goto_error = PlaywrightTimeoutError("playwright navigation timed out")
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(snapshot()),
        observer_factory=Observer,
    )

    with pytest.raises(PreclickPageChanged, match="playwright navigation timed out"):
        await submitter.run(**TARGET)

    assert page.submit_clicks == 0


@pytest.mark.asyncio
async def test_duplicate_submit_actions_fail_before_edit() -> None:
    page = Page()
    page.submit_button_count = 2
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(snapshot()),
        observer_factory=Observer,
    )

    with pytest.raises(PreclickPageChanged, match="exactly one review submission action"):
        await submitter.run(**TARGET)

    assert page.name_clicks == 0
    assert page.submit_clicks == 0
