import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

import pytest

from ozon_repair.browser.login import LoginState
from ozon_repair.domain.models import Account, AccountStatus, ScanTarget, Shop
from ozon_repair.error_contract.guard import WriteRequestBlocked
from ozon_repair.error_contract.models import PageErrorEvidence, ResponseCandidate
from ozon_repair.error_contract.observer import ObservationBuffer
from ozon_repair.error_contract.service import (
    ErrorContractDiscoveryFailed,
    ErrorContractDiscoveryRejected,
    ErrorContractDiscoveryService,
    SellerErrorListNavigator,
)


def candidate(number: int, *, text: str = "名称 错误") -> ResponseCandidate:
    return ResponseCandidate(
        item_id=str(number),
        offer_id=f"offer-{number}",
        error_text=text,
        response_method="POST",
        response_path=f"/api/items/{number}/errors",
        response_field_path="$.items[0].error.message",
    )


class Buffer:
    def __init__(self) -> None:
        self.observed_response_count = 0
        self.drained_response_count = 0
        self.arrival_watermark = 0
        self.pending: list[tuple[int, list[ResponseCandidate]]] = []
        self.arrived_sequences: set[int] = set()
        self.settled_sequences: set[int] = set()
        self.observed_sequences: set[int] = set()
        self.drained_sequences: set[int] = set()
        self.drain_calls = 0

    def add(self, values: list[ResponseCandidate]) -> None:
        sequence = self.arrival_watermark
        self.arrival_watermark += 1
        self.pending.append((sequence, values))
        self.arrived_sequences.add(sequence)
        self.settled_sequences.add(sequence)
        self.observed_sequences.add(sequence)
        self.observed_response_count += 1

    def drain_new_candidates(
        self, *, after_sequence: int = 0
    ) -> tuple[ResponseCandidate, ...]:
        self.drain_calls += 1
        values = tuple(
            candidate
            for sequence, candidates in self.pending
            if sequence >= after_sequence
            for candidate in candidates
        )
        self.drained_sequences.update(sequence for sequence, _ in self.pending)
        self.pending.clear()
        self.drained_response_count = len(self.drained_sequences)
        return values

    def observed_response_count_after(self, sequence: int) -> int:
        return sum(value >= sequence for value in self.observed_sequences)

    def arrived_response_count_after(self, sequence: int) -> int:
        return sum(value >= sequence for value in self.arrived_sequences)

    def settled_response_count_after(self, sequence: int) -> int:
        return sum(value >= sequence for value in self.settled_sequences)

    def pending_response_count_after(self, sequence: int) -> int:
        return self.arrived_response_count_after(
            sequence
        ) - self.settled_response_count_after(sequence)

    def drained_response_count_after(self, sequence: int) -> int:
        return sum(value >= sequence for value in self.drained_sequences)


class FakePage:
    def __init__(self) -> None:
        self.url = "https://seller.ozon.ru/app/products/"

    def locator(self, selector: str):  # type: ignore[no-untyped-def]
        assert selector == "html"
        return self

    async def get_attribute(self, name: str) -> str:
        assert name == "lang"
        return "zh-Hans"


class FakeSessions:
    def __init__(self, page: FakePage) -> None:
        self.page = page
        self.calls = 0

    async def get_or_activate(self, *, account_id: int):  # type: ignore[no-untyped-def]
        assert account_id == 1
        self.calls += 1
        return type("Context", (), {"pages": [self.page]})()


class FakeAccounts:
    def __init__(self) -> None:
        self.account = Account(
            id=1,
            account_code="account-1",
            email_hint="masked",
            user_data_dir="profiles/account-1",
            status=AccountStatus.AUTHENTICATED,
            enabled=True,
            created_at=datetime(2026, 7, 20, tzinfo=UTC),
        )
        self.shop = Shop(1, 1, "company-1", "Ozon-839", True)

    def get_account(self, account_id: int) -> Account:
        if account_id != self.account.id:
            raise KeyError(account_id)
        return self.account

    def get_shop(self, shop_id: int) -> Shop:
        if shop_id != self.shop.id:
            raise KeyError(shop_id)
        return self.shop


class FakeRepository:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.fail_error: Exception | None = None
        self.get_error: Exception | None = None

    def start(self, target: ScanTarget, requested_samples: int) -> int:
        self.calls.append(("start", target, requested_samples))
        return 41

    def recover_interrupted(self) -> int:
        self.calls.append(("recover_interrupted",))
        return 1

    def update_progress(self, run_id: int, stage: str, *counts: int) -> None:
        self.calls.append(("progress", run_id, stage, *counts))

    def complete(self, run_id: int, samples, evaluation, **counts):  # type: ignore[no-untyped-def]
        self.calls.append(("complete", run_id, tuple(samples), evaluation, counts))

    def fail(
        self,
        run_id: int,
        error_type: str,
        error_message: str,
        *,
        blocked_request_method: object = None,
        blocked_request_path: object = None,
    ) -> None:
        self.calls.append(
            (
                "fail",
                run_id,
                error_type,
                error_message,
                blocked_request_method,
                blocked_request_path,
            )
        )
        if self.fail_error:
            raise self.fail_error

    def get(self, run_id: int) -> dict[str, object]:
        self.calls.append(("get", run_id))
        if self.get_error is not None:
            raise self.get_error
        complete = next((call for call in self.calls if call[0] == "complete"), None)
        failed = next((call for call in self.calls if call[0] == "fail"), None)
        progress = next(
            (call for call in reversed(self.calls) if call[0] == "progress"), None
        )
        return {
            "run": {
                "id": run_id,
                "state": complete[3].state if complete else "failed" if failed else "running",
                "stage": (
                    "finished"
                    if complete or failed
                    else progress[2]
                    if progress
                    else "listening"
                ),
            }
        }


def test_recover_interrupted_delegates_to_repository() -> None:
    rig = Rig()
    service = rig.service([])

    assert service.recover_interrupted() == 1
    assert ("recover_interrupted",) in rig.repository.calls


class FakeNetworkObserver:
    def __init__(self) -> None:
        self.buffer = Buffer()
        self.entered = False
        self.exited = False
        self.exit_error: Exception | None = None

    @asynccontextmanager
    async def capture(self, page):  # type: ignore[no-untyped-def]
        self.entered = True
        try:
            yield self.buffer
        finally:
            self.exited = True
            if self.exit_error:
                raise self.exit_error


class FakeGuard:
    def __init__(self) -> None:
        self.entered = False
        self.exited = False
        self.exit_error: Exception | None = None

    @asynccontextmanager
    async def protect(self, page):  # type: ignore[no-untyped-def]
        self.entered = True
        try:
            yield
        finally:
            self.exited = True
            if self.exit_error:
                raise self.exit_error


class FakeCompanyObserver:
    def __init__(self, network: FakeNetworkObserver, first: list[ResponseCandidate]) -> None:
        self.network = network
        self.first = first

    async def observe(self, page):  # type: ignore[no-untyped-def]
        self.network.buffer.add(self.first)
        return "company-1"


class FakeNavigator:
    def __init__(
        self,
        network: FakeNetworkObserver,
        pages: list[list[ResponseCandidate]],
        signatures: list[str | None] | None = None,
    ) -> None:
        self.network = network
        self.pages = list(pages)
        self.signatures = (
            signatures
            if signatures is not None
            else [f"page-{index}" for index in range(len(pages) + 1)]
        )
        self.page_index = 0
        self.calls = 0
        self.signature_calls = 0

    async def advance(self, page) -> bool:  # type: ignore[no-untyped-def]
        self.calls += 1
        if not self.pages:
            return False
        self.network.buffer.add(self.pages.pop(0))
        self.page_index += 1
        return True

    async def page_signature(  # type: ignore[no-untyped-def]
        self, page, *, after_sequence: int
    ) -> str | None:
        assert after_sequence >= 0
        self.signature_calls += 1
        if self.page_index >= len(self.signatures):
            return None
        return self.signatures[self.page_index]


class FakeReader:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.overrides: dict[str, PageErrorEvidence | Exception] = {}

    async def read(self, page, value: ResponseCandidate) -> PageErrorEvidence:  # type: ignore[no-untyped-def]
        self.calls.append(value.item_id)
        override = self.overrides.get(value.item_id)
        if isinstance(override, BaseException):
            raise override
        if override is not None:
            return override
        return PageErrorEvidence(value.item_id, value.offer_id, (value.error_text,))


@dataclass
class Rig:
    accounts: FakeAccounts = field(default_factory=FakeAccounts)
    repository: FakeRepository = field(default_factory=FakeRepository)
    page: FakePage = field(default_factory=FakePage)
    network: FakeNetworkObserver = field(default_factory=FakeNetworkObserver)
    guard: FakeGuard = field(default_factory=FakeGuard)
    reader: FakeReader = field(default_factory=FakeReader)

    def service(
        self,
        first: list[ResponseCandidate] | None = None,
        pages: list[list[ResponseCandidate]] | None = None,
        page_signatures: list[str | None] | None = None,
        **kwargs,  # type: ignore[no-untyped-def]
    ) -> ErrorContractDiscoveryService:
        navigator = FakeNavigator(self.network, pages or [], page_signatures)
        self.navigator = navigator
        kwargs.setdefault("sleep", lambda _: asyncio.sleep(0))
        response_wait_attempts = kwargs.pop("response_wait_attempts", 3)
        return ErrorContractDiscoveryService(
            accounts=self.accounts,
            repository=self.repository,
            sessions=FakeSessions(self.page),
            login_detector=lambda page: asyncio.sleep(0, result=LoginState.AUTHENTICATED),
            company_observer=FakeCompanyObserver(self.network, first or []),
            network_observer=self.network,
            guard=self.guard,
            page_reader=self.reader,
            list_navigator=navigator,
            response_wait_attempts=response_wait_attempts,
            **kwargs,
        )


@pytest.mark.asyncio
async def test_rejects_wrong_target_before_repository_session_or_network() -> None:
    rig = Rig()
    service = rig.service()

    with pytest.raises(ErrorContractDiscoveryRejected):
        await service.discover(ScanTarget(1, 2))

    assert rig.repository.calls == []
    assert rig.network.entered is False


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["missing", "disabled", "cross_account", "sessions", "login"])
async def test_preflight_rejects_unavailable_target_or_session_or_login(problem: str) -> None:
    rig = Rig()
    service = rig.service()
    if problem == "missing":
        rig.accounts.get_shop = lambda shop_id: (_ for _ in ()).throw(KeyError(shop_id))  # type: ignore[method-assign]
    elif problem == "disabled":
        rig.accounts.shop = replace(rig.accounts.shop, enabled=False)
    elif problem == "cross_account":
        rig.accounts.shop = replace(rig.accounts.shop, account_id=2)
    elif problem == "sessions":
        service.sessions = None
    else:
        service.login_detector = lambda page: asyncio.sleep(0, result=LoginState.LOGIN_REQUIRED)

    with pytest.raises(ErrorContractDiscoveryRejected):
        await service.discover(ScanTarget(1, 1))

    assert rig.repository.calls == []
    assert rig.network.entered is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state",
    [LoginState.LOGIN_REQUIRED, LoginState.VERIFICATION_REQUIRED, LoginState.UNKNOWN],
)
async def test_all_unauthenticated_states_use_one_fixed_preflight_message(
    state: LoginState,
) -> None:
    rig = Rig()
    service = rig.service()
    service.login_detector = lambda page: asyncio.sleep(0, result=state)

    with pytest.raises(ErrorContractDiscoveryRejected) as caught:
        await service.discover(ScanTarget(1, 1))

    assert str(caught.value) == "Ozon login requires employee verification"
    assert rig.repository.calls == []


@pytest.mark.asyncio
async def test_thirty_matches_complete_validated_after_context_cleanup() -> None:
    rig = Rig()
    service = rig.service([candidate(number) for number in range(1, 31)])

    result = await service.discover(ScanTarget(1, 1))

    assert result["run"]["state"] == "validated"
    assert rig.reader.calls == [str(number) for number in range(1, 31)]
    assert rig.guard.exited and rig.network.exited
    complete = next(call for call in rig.repository.calls if call[0] == "complete")
    assert complete[4] == {"observed_response_count": 1, "candidate_count": 30}
    assert rig.repository.calls.index(complete) > 0


@pytest.mark.asyncio
async def test_full_first_page_does_not_require_identity_used_only_for_pagination() -> None:
    rig = Rig()
    service = rig.service(
        [candidate(number) for number in range(1, 31)],
        page_signatures=[],
    )

    result = await service.discover(ScanTarget(1, 1))

    assert result["run"]["state"] == "validated"
    assert rig.navigator.signature_calls == 0


@pytest.mark.asyncio
async def test_detail_reader_stage_never_drains_list_observer_again() -> None:
    rig = Rig()
    original_read = rig.reader.read

    async def read_with_detail_response(
        page: object, value: ResponseCandidate
    ) -> PageErrorEvidence:
        if not rig.reader.calls:
            rig.network.buffer.add([candidate(999)])
        return await original_read(page, value)

    rig.reader.read = read_with_detail_response  # type: ignore[method-assign]
    service = rig.service([candidate(number) for number in range(1, 31)])

    await service.discover(ScanTarget(1, 1))

    assert len(rig.reader.calls) == 30
    assert "999" not in rig.reader.calls
    assert rig.network.buffer.drain_calls == 1
    complete = next(call for call in rig.repository.calls if call[0] == "complete")
    assert complete[4] == {"observed_response_count": 2, "candidate_count": 30}


@pytest.mark.asyncio
async def test_wait_aggregates_out_of_order_contiguous_observation_before_returning() -> None:
    rig = Rig()
    observed = ObservationBuffer()
    observed._mark_arrived(0)
    observed._mark_arrived(1)
    observed._mark_observed(0)
    observed._mark_observed(1)
    observed._settle(1, (candidate(2),))
    sleep_calls = 0

    async def settle_missing_first(_: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        observed._settle(0, (candidate(1),))

    service = rig.service(sleep=settle_missing_first)

    values = await service._wait_and_drain(observed, 0)

    assert [value.item_id for value in values] == ["1", "2"]
    assert sleep_calls >= 1


@pytest.mark.asyncio
async def test_wait_does_not_return_until_all_new_arrivals_settle() -> None:
    rig = Rig()
    observed = ObservationBuffer()
    observed._mark_arrived(0)
    observed._mark_arrived(1)
    observed._mark_observed(0)
    observed._settle(0, (candidate(1),))
    sleep_calls = 0

    async def settle_slow_second(_: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 3:
            observed._mark_observed(1)
            observed._settle(1, (candidate(2),))

    service = rig.service(
        sleep=settle_slow_second,
        response_wait_attempts=6,
    )

    values = await service._wait_and_drain(observed, 0)

    assert sleep_calls >= 3
    assert [value.item_id for value in values] == ["1", "2"]


@pytest.mark.asyncio
async def test_wait_ignores_unsettled_arrival_before_page_baseline() -> None:
    rig = Rig()
    observed = ObservationBuffer()
    observed._mark_arrived(0)
    baseline = observed.arrival_watermark
    observed._mark_arrived(1)
    observed._mark_observed(1)
    observed._settle(1, (candidate(2),))
    service = rig.service(response_wait_attempts=3)

    values = await service._wait_and_drain(observed, baseline)

    assert [value.item_id for value in values] == ["2"]
    observed._mark_observed(0)
    observed._settle(0, (candidate(1),))
    assert observed.drain_new_candidates(after_sequence=baseline) == ()


@pytest.mark.asyncio
async def test_page_identity_uses_same_baseline_as_candidate_drain() -> None:
    rig = Rig()
    observed = ObservationBuffer()
    observed._mark_arrived(0)
    observed._mark_observed(0)
    observed._mark_page_identity(0, "initial-page")
    observed._settle(0, (candidate(1),))
    observed.drain_new_candidates()
    assert observed.consume_page_identity(after_sequence=0) == "initial-page"

    observed._mark_arrived(1)
    baseline = observed.arrival_watermark
    observed._mark_arrived(2)
    observed._mark_observed(2)
    observed._mark_page_identity(2, "new-page")
    observed._settle(2, (candidate(3),))
    observed._mark_observed(1)
    observed._mark_page_identity(1, "late-old-page")
    observed._settle(1, (candidate(2),))

    class BaselineIdentityNavigator:
        def __init__(self) -> None:
            self.baselines: list[int] = []

        async def page_signature(
            self, page: object, *, after_sequence: int
        ) -> str:
            self.baselines.append(after_sequence)
            return observed.consume_page_identity(after_sequence=after_sequence)

    navigator = BaselineIdentityNavigator()
    service = rig.service()
    service.list_navigator = navigator  # type: ignore[assignment]

    values = await service._wait_and_drain(observed, baseline)
    seen = {"initial-page"}
    await service._record_page_signature(rig.page, seen, baseline)

    assert [value.item_id for value in values] == ["3"]
    assert seen == {"initial-page", "new-page"}
    assert navigator.baselines == [baseline]
    observed._mark_page_identity(1, "late-old-page-after-consume")
    with pytest.raises(RuntimeError, match="stable identity is unavailable"):
        observed.consume_page_identity(after_sequence=0)


@pytest.mark.asyncio
async def test_wait_rejects_settled_ignored_responses_as_business_success() -> None:
    rig = Rig()
    observed = ObservationBuffer()
    observed._mark_arrived(0)
    observed._settle(0, ())
    service = rig.service(response_wait_attempts=2)

    with pytest.raises(RuntimeError, match="response observation timed out"):
        await service._wait_and_drain(observed, 0)


@pytest.mark.asyncio
async def test_wait_fails_closed_when_arrival_watermark_never_becomes_quiet() -> None:
    rig = Rig()
    observed = ObservationBuffer()
    observed._mark_arrived(0)
    observed._mark_observed(0)
    observed._settle(0, (candidate(1),))

    async def add_another_settled_response(_: float) -> None:
        sequence = observed.arrival_watermark
        observed._mark_arrived(sequence)
        observed._settle(sequence, ())

    service = rig.service(
        sleep=add_another_settled_response,
        response_wait_attempts=4,
    )

    with pytest.raises(RuntimeError, match="response observation timed out"):
        await service._wait_and_drain(observed, 0)


@pytest.mark.asyncio
async def test_repository_starts_only_after_guard_and_network_enter_before_navigation() -> None:
    rig = Rig()

    class TimingRepository(FakeRepository):
        def start(self, target: ScanTarget, requested_samples: int) -> int:
            assert rig.guard.entered is True
            assert rig.network.entered is True
            assert rig.network.buffer.observed_response_count == 0
            return super().start(target, requested_samples)

    rig.repository = TimingRepository()
    await rig.service([candidate(1)]).discover(ScanTarget(1, 1))

    assert rig.repository.calls[0][0] == "start"


@pytest.mark.asyncio
async def test_exhausted_twenty_nine_is_insufficient() -> None:
    rig = Rig()
    service = rig.service([candidate(number) for number in range(1, 30)])

    result = await service.discover(ScanTarget(1, 1))

    assert result["run"]["state"] == "insufficient_samples"
    assert rig.navigator.calls == 1


@pytest.mark.asyncio
async def test_mismatch_and_missing_are_persisted_as_rejected_without_early_stop() -> None:
    rig = Rig()
    values = [candidate(number) for number in range(1, 31)]
    rig.reader.overrides["1"] = PageErrorEvidence(
        "1",
        "offer-1",
        ("  其他  ", "错误", "其他"),
    )
    rig.reader.overrides["2"] = PageErrorEvidence("2", "offer-2", ())
    service = rig.service(values)

    result = await service.discover(ScanTarget(1, 1))

    assert result["run"]["state"] == "rejected"
    assert len(rig.reader.calls) == 30
    complete = next(call for call in rig.repository.calls if call[0] == "complete")
    samples = complete[2]
    assert samples[0].page_error_text == "其他\n错误"
    assert samples[1].page_error_text is None


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", ["path", "field"])
async def test_response_path_or_field_drift_completes_rejected(drift: str) -> None:
    rig = Rig()
    values = [candidate(number) for number in range(1, 31)]
    if drift == "path":
        values[-1] = replace(values[-1], response_path="/api/other/errors")
    else:
        values[-1] = replace(values[-1], response_field_path="$.other.error.message")

    result = await rig.service(values).discover(ScanTarget(1, 1))

    assert result["run"]["state"] == "rejected"


@pytest.mark.asyncio
async def test_deduplicates_normalized_evidence_and_limits_to_thirty() -> None:
    rig = Rig()
    first = [candidate(1), candidate(1, text="  名称   错误  ")]
    pages = [[candidate(number) for number in range(2, 40)]]
    service = rig.service(first, pages)

    await service.discover(ScanTarget(1, 1))

    assert rig.reader.calls == [str(number) for number in range(1, 31)]
    complete = next(call for call in rig.repository.calls if call[0] == "complete")
    assert complete[4]["candidate_count"] == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["item", "offer"])
async def test_page_identity_mismatch_fails_started_run(field: str) -> None:
    rig = Rig()
    evidence = PageErrorEvidence("1", "offer-1", ("名称 错误",))
    rig.reader.overrides["1"] = replace(
        evidence,
        item_id="999" if field == "item" else evidence.item_id,
        offer_id="wrong" if field == "offer" else evidence.offer_id,
    )
    service = rig.service([candidate(1)])

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    assert any(call[0] == "fail" for call in rig.repository.calls)
    assert not any(call[0] == "complete" for call in rig.repository.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["company", "origin", "lang"])
async def test_company_origin_or_language_failure_records_failed(problem: str) -> None:
    rig = Rig()
    service = rig.service([candidate(1)])
    if problem == "company":
        service.company_observer = type(
            "Company",
            (),
            {"observe": lambda self, page: asyncio.sleep(0, result="wrong")},
        )()
    elif problem == "origin":
        rig.page.url = "https://evil.example/app/products/"
    else:
        rig.page.get_attribute = lambda name: asyncio.sleep(0, result="zh")  # type: ignore[method-assign]

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    assert rig.repository.calls[0][0] == "start"
    assert rig.repository.calls[-1][0] == "fail"


@pytest.mark.asyncio
async def test_repeated_nonempty_page_signature_fails() -> None:
    rig = Rig()
    same = [candidate(1)]
    service = rig.service(same, [same], page_signatures=["cursor-1", "cursor-1"])

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    assert any(call[0] == "fail" for call in rig.repository.calls)


@pytest.mark.asyncio
async def test_repeated_real_page_signature_ignores_candidate_order() -> None:
    rig = Rig()
    first = [candidate(1), candidate(2)]
    service = rig.service(
        first,
        [list(reversed(first))],
        page_signatures=[" full-page-1 ", "full-page-1"],
    )

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    assert any(call[0] == "fail" for call in rig.repository.calls)


@pytest.mark.asyncio
async def test_consecutive_empty_pages_fail_on_repeated_signature() -> None:
    rig = Rig()
    service = rig.service([], [[]], page_signatures=["cursor-empty", "cursor-empty"])

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    assert rig.navigator.calls == 1
    assert any(call[0] == "fail" for call in rig.repository.calls)


@pytest.mark.asyncio
async def test_distinct_empty_pages_continue_until_exhausted() -> None:
    rig = Rig()
    service = rig.service(
        [],
        [[]],
        page_signatures=["cursor-empty-1", "cursor-empty-2"],
    )

    result = await service.discover(ScanTarget(1, 1))

    assert result["run"]["state"] == "insufficient_samples"
    assert rig.navigator.calls == 2


@pytest.mark.asyncio
async def test_missing_stable_identity_after_pagination_fails_closed() -> None:
    rig = Rig()
    service = rig.service([], [[]], page_signatures=["cursor-empty-1"])

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    assert rig.navigator.calls == 1
    assert any(call[0] == "fail" for call in rig.repository.calls)


@pytest.mark.asyncio
async def test_same_candidates_on_distinct_real_pages_do_not_imply_repeat() -> None:
    rig = Rig()
    same = [candidate(1)]
    service = rig.service(
        same,
        [same],
        page_signatures=["cursor-1", "cursor-2"],
    )

    result = await service.discover(ScanTarget(1, 1))

    assert result["run"]["state"] == "insufficient_samples"
    assert rig.navigator.calls == 2


@pytest.mark.asyncio
async def test_response_timeout_after_advance_fails() -> None:
    rig = Rig()

    class NoResponseNavigator:
        async def page_signature(  # type: ignore[no-untyped-def]
            self, page, *, after_sequence: int
        ) -> str:
            return "page-1"

        async def advance(self, page) -> bool:  # type: ignore[no-untyped-def]
            return True

    service = rig.service([candidate(1)])
    service.list_navigator = NoResponseNavigator()

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    assert any(call[0] == "fail" for call in rig.repository.calls)


@pytest.mark.asyncio
async def test_navigator_exception_records_failed() -> None:
    rig = Rig()

    class BrokenNavigator:
        async def page_signature(  # type: ignore[no-untyped-def]
            self, page, *, after_sequence: int
        ) -> str:
            return "page-1"

        async def advance(self, page) -> bool:  # type: ignore[no-untyped-def]
            raise RuntimeError("page body must not be persisted")

    service = rig.service([candidate(1)])
    service.list_navigator = BrokenNavigator()

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    failure = next(call for call in rig.repository.calls if call[0] == "fail")
    assert failure[3] == "error contract discovery dependency failed"
    assert failure[4:] == (None, None)


@pytest.mark.asyncio
async def test_write_violation_after_start_records_failed_without_complete() -> None:
    rig = Rig()

    class BlockedCompany:
        async def observe(self, page) -> str:  # type: ignore[no-untyped-def]
            raise WriteRequestBlocked(method="POST", path="/api/example")

    service = rig.service([candidate(1)])
    service.company_observer = BlockedCompany()

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    assert [call[0] for call in rig.repository.calls] == ["start", "fail"]
    assert rig.repository.calls[-1] == (
        "fail",
        41,
        "write_request_blocked",
        "seller write request was blocked",
        "POST",
        "/api/example",
    )


@pytest.mark.asyncio
async def test_ambiguous_write_violation_records_no_diagnostic() -> None:
    rig = Rig()

    class BlockedCompany:
        async def observe(self, page) -> str:  # type: ignore[no-untyped-def]
            raise WriteRequestBlocked()

    service = rig.service([candidate(1)])
    service.company_observer = BlockedCompany()

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    assert rig.repository.calls[-1] == (
        "fail",
        41,
        "write_request_blocked",
        "seller write request was blocked",
        None,
        None,
    )


@pytest.mark.asyncio
async def test_one_hundred_page_action_cap_fails_closed() -> None:
    rig = Rig()
    pages = [
        [replace(candidate(1), offer_id=f"offer-page-{page_number}")]
        for page_number in range(1, 101)
    ]
    service = rig.service([candidate(1)], pages)

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    assert rig.navigator.calls == 100
    assert any(call[0] == "fail" for call in rig.repository.calls)


@pytest.mark.asyncio
async def test_cleanup_failure_prevents_complete_and_records_failed() -> None:
    rig = Rig()
    rig.network.exit_error = RuntimeError("cleanup token=secret")
    service = rig.service([candidate(number) for number in range(1, 31)])

    with pytest.raises(ErrorContractDiscoveryFailed):
        await service.discover(ScanTarget(1, 1))

    assert not any(call[0] == "complete" for call in rig.repository.calls)
    failure = next(call for call in rig.repository.calls if call[0] == "fail")
    assert "secret" not in failure[3]


@pytest.mark.asyncio
async def test_cancellation_records_failed_then_propagates() -> None:
    rig = Rig()
    rig.reader.overrides["1"] = asyncio.CancelledError()
    service = rig.service([candidate(1)])

    with pytest.raises(asyncio.CancelledError):
        await service.discover(ScanTarget(1, 1))

    failure = next(call for call in rig.repository.calls if call[0] == "fail")
    assert failure[2] == "CancelledError"


@pytest.mark.asyncio
async def test_cancellation_propagates_unchanged_when_failure_recording_also_fails() -> None:
    rig = Rig()
    cancellation = asyncio.CancelledError("caller cancellation")
    rig.reader.overrides["1"] = cancellation
    rig.repository.fail_error = RuntimeError("database unavailable")
    service = rig.service([candidate(1)])

    with pytest.raises(asyncio.CancelledError) as caught:
        await service.discover(ScanTarget(1, 1))

    assert caught.value is cancellation
    assert any(call[0] == "fail" for call in rig.repository.calls)


@pytest.mark.asyncio
async def test_failure_recording_failure_uses_fixed_message() -> None:
    rig = Rig()
    rig.repository.fail_error = RuntimeError("database token=secret")
    rig.reader.overrides["1"] = RuntimeError("page token=secret")
    service = rig.service(
        [candidate(1)],
        redact=lambda value: value.replace("secret", "[REDACTED]"),
    )

    with pytest.raises(
        ErrorContractDiscoveryFailed,
        match="^error contract discovery could not record failure$",
    ):
        await service.discover(ScanTarget(1, 1))


def test_get_only_delegates_to_repository() -> None:
    rig = Rig()
    service = rig.service()

    assert service.get(77)["run"]["id"] == 77
    assert rig.repository.calls == [("get", 77)]


def test_public_package_exports_discovery_service_and_errors() -> None:
    import ozon_repair.error_contract as package

    assert package.ErrorContractDiscoveryService is ErrorContractDiscoveryService
    assert package.ErrorContractDiscoveryRejected is ErrorContractDiscoveryRejected
    assert package.ErrorContractDiscoveryFailed is ErrorContractDiscoveryFailed


@pytest.mark.asyncio
async def test_default_navigator_accepts_explicit_verified_identity_reader() -> None:
    class VerifiedReader:
        async def read(  # type: ignore[no-untyped-def]
            self, page, *, after_sequence: int
        ) -> str:
            assert after_sequence == 7
            return "  items:101:offer-a | 202:offer-b  "

    page = type(
        "Page",
        (),
        {"url": "https://seller.ozon.ru/app/products/?filter=errors"},
    )()
    navigator = SellerErrorListNavigator(identity_reader=VerifiedReader())

    signature = await navigator.page_signature(page, after_sequence=7)

    assert signature == "items:101:offer-a | 202:offer-b"


@pytest.mark.asyncio
async def test_default_navigator_rejects_empty_verified_identity() -> None:
    class EmptyReader:
        async def read(  # type: ignore[no-untyped-def]
            self, page, *, after_sequence: int
        ) -> str:
            return "  \t "

    page = type("Page", (), {"url": "https://seller.ozon.ru/app/products/?__rr=1"})()

    with pytest.raises(RuntimeError, match="stable identity is unavailable"):
        await SellerErrorListNavigator(
            identity_reader=EmptyReader()
        ).page_signature(page, after_sequence=0)


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_identity", [None, 0, object()])
async def test_default_navigator_rejects_non_string_verified_identity(
    raw_identity: object,
) -> None:
    class InvalidReader:
        async def read(  # type: ignore[no-untyped-def]
            self, page, *, after_sequence: int
        ) -> object:
            return raw_identity

    page = type("Page", (), {"url": "https://seller.ozon.ru/app/products/"})()

    with pytest.raises(RuntimeError, match="stable identity is unavailable"):
        await SellerErrorListNavigator(
            identity_reader=InvalidReader()  # type: ignore[arg-type]
        ).page_signature(page, after_sequence=0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("visible", "enabled", "expected", "clicks"),
    [([], [], False, 0), ([True], [False], False, 0), ([True], [True], True, 1)],
)
async def test_default_navigator_only_clicks_one_visible_enabled_semantic_button(
    visible: list[bool],
    enabled: list[bool],
    expected: bool,
    clicks: int,
) -> None:
    class Button:
        def __init__(self, index: int) -> None:
            self.index = index
            self.clicks = 0

        async def is_visible(self) -> bool:
            return visible[self.index]

        async def is_enabled(self) -> bool:
            return enabled[self.index]

        async def click(self) -> None:
            self.clicks += 1

    buttons = [Button(index) for index in range(len(visible))]

    class Locator:
        async def count(self) -> int:
            return len(buttons)

        def nth(self, index: int) -> Button:
            return buttons[index]

    class Page:
        def get_by_role(self, role: str, *, name):  # type: ignore[no-untyped-def]
            assert role == "button"
            assert name.fullmatch("下一页")
            assert name.fullmatch("Следующая")
            assert name.fullmatch("Next")
            assert not name.fullmatch("Next page")
            return Locator()

    assert await SellerErrorListNavigator().advance(Page()) is expected
    assert sum(button.clicks for button in buttons) == clicks


@pytest.mark.asyncio
async def test_default_navigator_rejects_multiple_visible_buttons() -> None:
    class Button:
        async def is_visible(self) -> bool:
            return True

    class Locator:
        async def count(self) -> int:
            return 2

        def nth(self, index: int) -> Button:
            return Button()

    page = type("Page", (), {"get_by_role": lambda self, role, name: Locator()})()

    with pytest.raises(RuntimeError, match="ambiguous"):
        await SellerErrorListNavigator().advance(page)


def test_production_service_has_no_forbidden_business_chain_imports() -> None:
    source = __import__("pathlib").Path(
        "src/ozon_repair/error_contract/service.py"
    ).read_text(encoding="utf-8")
    imports = "\n".join(
        line for line in source.splitlines() if line.startswith(("from ", "import "))
    )
    forbidden = ("candidates", "reviews", "submissions", "seller_api", "ProductScanner")
    assert not any(name in imports for name in forbidden)


@pytest.mark.asyncio
async def test_start_returns_running_detail_before_background_finishes_and_holds_lease() -> None:
    rig = Rig()
    entered = asyncio.Event()
    release = asyncio.Event()
    original_read = rig.reader.read

    async def blocking_read(page, value):  # type: ignore[no-untyped-def]
        entered.set()
        await release.wait()
        return await original_read(page, value)

    rig.reader.read = blocking_read  # type: ignore[method-assign]
    service = rig.service([candidate(number) for number in range(1, 31)])

    detail = await service.start(ScanTarget(1, 1))
    assert detail["run"] == {"id": 41, "state": "running", "stage": "listening"}
    await entered.wait()
    with pytest.raises(RuntimeError, match="account browser operation is already active"):
        service.coordinator.acquire(1)

    release.set()
    for _ in range(100):
        if any(call[0] == "complete" for call in rig.repository.calls):
            break
        await asyncio.sleep(0)
    assert service.get(41)["run"]["state"] == "validated"
    async with service.coordinator.hold(1):
        pass


@pytest.mark.asyncio
async def test_discover_awaits_registered_task_and_persists_progress_stages() -> None:
    rig = Rig()
    service = rig.service([candidate(number) for number in range(1, 31)])

    result = await service.discover(ScanTarget(1, 1))

    assert result["run"]["state"] == "validated"
    stages = [call[2] for call in rig.repository.calls if call[0] == "progress"]
    assert stages[0] == "listening"
    assert "filtering" in stages
    assert stages.count("page_comparison") == 30
    assert stages[-1] == "finalizing"


@pytest.mark.asyncio
async def test_cancel_active_terminalizes_and_releases_background_task() -> None:
    rig = Rig()
    entered = asyncio.Event()

    async def blocked_read(page, value):  # type: ignore[no-untyped-def]
        entered.set()
        await asyncio.Event().wait()

    rig.reader.read = blocked_read  # type: ignore[method-assign]
    service = rig.service([candidate(number) for number in range(1, 31)])
    await service.start(ScanTarget(1, 1))
    await entered.wait()

    await service.cancel_active()

    assert any(call[:3] == ("fail", 41, "CancelledError") for call in rig.repository.calls)
    async with service.coordinator.hold(1):
        pass


@pytest.mark.asyncio
async def test_account_lease_remains_held_through_terminal_persistence() -> None:
    rig = Rig()
    service = rig.service([candidate(number) for number in range(1, 31)])
    original_complete = rig.repository.complete
    lease_was_held = False

    def checked_complete(*args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal lease_was_held
        with pytest.raises(RuntimeError, match="account browser operation is already active"):
            service.coordinator.acquire(1)
        lease_was_held = True
        return original_complete(*args, **kwargs)

    rig.repository.complete = checked_complete  # type: ignore[method-assign]

    await service.discover(ScanTarget(1, 1))

    assert lease_was_held is True
    async with service.coordinator.hold(1):
        pass


@pytest.mark.asyncio
async def test_start_detail_failure_cancels_registered_task_and_releases_lease() -> None:
    rig = Rig()
    rig.repository.get_error = RuntimeError("detail unavailable")
    service = rig.service([candidate(number) for number in range(1, 31)])

    with pytest.raises(RuntimeError, match="detail unavailable"):
        await service.start(ScanTarget(1, 1))

    assert any(call[:3] == ("fail", 41, "CancelledError") for call in rig.repository.calls)
    async with service.coordinator.hold(1):
        pass
