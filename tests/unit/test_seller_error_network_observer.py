import asyncio
import inspect
from dataclasses import dataclass, field

import pytest

from ozon_repair.error_contract.extractor import TitleErrorEvidenceExtractor
from ozon_repair.error_contract.observer import (
    ObservationBuffer,
    SellerErrorNetworkObserver,
    SellerResponseObservationError,
)


def title_error_payload(item_id: str = "101") -> dict[str, object]:
    return {
        "item_id": item_id,
        "offer_id": f"offer-{item_id}",
        "errors": [
            {
                "code": "TITLE_INVALID",
                "description": "商品名称不符合要求",
            }
        ],
    }


@dataclass
class EventRequest:
    method: str = "POST"


@dataclass
class EventResponse:
    url: str
    status: int = 200
    headers: dict[str, str] = field(
        default_factory=lambda: {"content-type": "application/json"}
    )
    body: object = field(default_factory=title_error_payload)
    request: EventRequest = field(default_factory=EventRequest)
    json_started: asyncio.Event | None = None
    json_gate: asyncio.Event | None = None
    json_error: Exception | None = None
    json_finished: asyncio.Event | None = None
    json_cancelled: bool = False

    async def json(self) -> object:
        try:
            if self.json_started is not None:
                self.json_started.set()
            if self.json_gate is not None:
                await self.json_gate.wait()
            if self.json_error is not None:
                raise self.json_error
            return self.body
        except asyncio.CancelledError:
            self.json_cancelled = True
            raise
        finally:
            if self.json_finished is not None:
                self.json_finished.set()


class EventPage:
    def __init__(self) -> None:
        self.listeners: dict[str, list[object]] = {}
        self.on_error: Exception | None = None
        self.on_error_after_add: Exception | None = None
        self.remove_calls: list[tuple[str, object]] = []
        self.remove_error: Exception | None = None
        self.remove_before_error = True

    def on(self, event: str, callback: object) -> None:
        if self.on_error is not None:
            raise self.on_error
        self.listeners.setdefault(event, []).append(callback)
        if self.on_error_after_add is not None:
            raise self.on_error_after_add

    def remove_listener(self, event: str, callback: object) -> None:
        self.remove_calls.append((event, callback))
        if self.remove_before_error:
            self.listeners[event].remove(callback)
        if self.remove_error is not None:
            raise self.remove_error
        if not self.remove_before_error:
            self.listeners[event].remove(callback)

    async def emit(self, event: str, value: object) -> None:
        for callback in tuple(self.listeners.get(event, ())):
            result = callback(value)  # type: ignore[operator]
            if inspect.isawaitable(result):
                await result
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_observer_drains_candidates_incrementally_in_response_arrival_order(
) -> None:
    page = EventPage()
    observer = SellerErrorNetworkObserver(TitleErrorEvidenceExtractor())

    async with observer.capture(page) as observed:
        await page.emit(
            "response",
            EventResponse(
                url="https://seller.ozon.ru/api/v2/product/errors?token=secret",
                headers={"Content-Type": "Application/Problem+JSON; Charset=UTF-8"},
                body=title_error_payload("202"),
            ),
        )
        await page.emit(
            "response",
            EventResponse(
                url="https://seller.ozon.ru/api/v2/product/errors",
                body=title_error_payload("101"),
            ),
        )
        first = observed.drain_new_candidates()
        assert [candidate.item_id for candidate in first] == ["202", "101"]
        assert first[0].response_method == "POST"
        assert first[0].response_path == "/api/v2/product/errors"
        assert observed.drain_new_candidates() == ()

        await page.emit(
            "response",
            EventResponse(
                url="https://seller.ozon.ru/api/v2/product/errors",
                body=title_error_payload("303"),
            ),
        )
        assert [candidate.item_id for candidate in observed.drain_new_candidates()] == [
            "303"
        ]

    assert observed.observed_response_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        EventResponse(
            url="http://seller.ozon.ru/api/v1/errors",
            body=title_error_payload("http"),
        ),
        EventResponse(
            url="https://evil.example/api/v1/errors",
            body=title_error_payload("foreign"),
        ),
        EventResponse(
            url="https://seller.ozon.ru/api/v1/errors",
            status=304,
            body=title_error_payload("status"),
        ),
        EventResponse(
            url="https://seller.ozon.ru/api/v1/errors",
            headers={"content-type": "text/html; charset=utf-8"},
            body=title_error_payload("html"),
        ),
        EventResponse(
            url="https://seller.ozon.ru/static/config.json",
            body=title_error_payload("static"),
        ),
        *[
            EventResponse(
                url=f"https://seller.ozon.ru/api/v1{fragment}/events",
                body=title_error_payload(fragment),
            )
            for fragment in (
                "/chat",
                "/notification",
                "/analytics",
                "/metrics",
                "/poll",
                "/advert",
            )
        ],
    ],
)
async def test_observer_ignores_non_business_responses(response: EventResponse) -> None:
    page = EventPage()

    async with SellerErrorNetworkObserver(
        TitleErrorEvidenceExtractor()
    ).capture(page) as observed:
        await page.emit("response", response)

    assert observed.observed_response_count == 0
    assert observed.arrived_response_count_after(0) == 1
    assert observed.settled_response_count_after(0) == 1
    assert observed.pending_response_count_after(0) == 0
    assert observed.drain_new_candidates() == ()


@pytest.mark.asyncio
async def test_invalid_json_is_ignored_without_counting_or_crashing() -> None:
    page = EventPage()
    response = EventResponse(
        url="https://seller.ozon.ru/api/v1/errors",
        json_error=ValueError("invalid json includes secret-payload"),
    )

    async with SellerErrorNetworkObserver(
        TitleErrorEvidenceExtractor()
    ).capture(page) as observed:
        await page.emit("response", response)

    assert observed.observed_response_count == 0
    assert observed.arrived_response_count_after(0) == 1
    assert observed.settled_response_count_after(0) == 1
    assert observed.pending_response_count_after(0) == 0
    assert observed.drain_new_candidates() == ()


@pytest.mark.asyncio
async def test_malformed_response_url_is_ignored_without_leaking_parser_error() -> None:
    page = EventPage()
    response = EventResponse(
        url="https://seller.ozon.ru:invalid/api/v1/errors?token=secret",
    )

    async with SellerErrorNetworkObserver(
        TitleErrorEvidenceExtractor()
    ).capture(page) as observed:
        await page.emit("response", response)

    assert observed.observed_response_count == 0
    assert observed.drain_new_candidates() == ()


@pytest.mark.asyncio
async def test_capture_detaches_then_waits_for_pending_response_before_final_drain(
) -> None:
    page = EventPage()
    started = asyncio.Event()
    gate = asyncio.Event()
    response = EventResponse(
        url="https://seller.ozon.ru/api/v1/errors",
        body=title_error_payload("tail"),
        json_started=started,
        json_gate=gate,
    )
    observer = SellerErrorNetworkObserver(TitleErrorEvidenceExtractor())
    observed = None

    async def capture_once() -> None:
        nonlocal observed
        async with observer.capture(page) as buffer:
            observed = buffer
            await page.emit("response", response)

    capture_task = asyncio.create_task(capture_once())
    await started.wait()
    await asyncio.sleep(0)

    assert capture_task.done() is False
    gate.set()
    await capture_task

    assert observed is not None
    assert [candidate.item_id for candidate in observed.drain_new_candidates()] == [
        "tail"
    ]
    assert page.listeners["response"] == []
    assert len(page.remove_calls) == 1


@pytest.mark.asyncio
async def test_exit_drains_concurrent_responses_in_listener_arrival_order() -> None:
    page = EventPage()
    first_started = asyncio.Event()
    first_gate = asyncio.Event()
    first = EventResponse(
        url="https://seller.ozon.ru/api/v1/errors",
        body=title_error_payload("first"),
        json_started=first_started,
        json_gate=first_gate,
    )
    second = EventResponse(
        url="https://seller.ozon.ru/api/v1/errors",
        body=title_error_payload("second"),
    )

    async with SellerErrorNetworkObserver(
        TitleErrorEvidenceExtractor()
    ).capture(page) as observed:
        await page.emit("response", first)
        await first_started.wait()
        await page.emit("response", second)
        assert observed.drain_new_candidates() == ()
        first_gate.set()

    assert [candidate.item_id for candidate in observed.drain_new_candidates()] == [
        "first",
        "second",
    ]


@pytest.mark.asyncio
async def test_arrival_watermark_excludes_slow_pre_action_response_from_next_page() -> None:
    page = EventPage()
    prior_started = asyncio.Event()
    prior_gate = asyncio.Event()
    prior_finished = asyncio.Event()
    next_finished = asyncio.Event()
    prior = EventResponse(
        url="https://seller.ozon.ru/api/v1/errors",
        body=title_error_payload("prior"),
        json_started=prior_started,
        json_gate=prior_gate,
        json_finished=prior_finished,
    )
    next_page = EventResponse(
        url="https://seller.ozon.ru/api/v1/errors",
        body=title_error_payload("next"),
        json_finished=next_finished,
    )

    async with SellerErrorNetworkObserver(
        TitleErrorEvidenceExtractor()
    ).capture(page) as observed:
        await page.emit("response", prior)
        await prior_started.wait()
        action_watermark = observed.arrival_watermark
        await page.emit("response", next_page)
        await next_finished.wait()

        assert action_watermark == 1
        assert observed.observed_response_count_after(action_watermark) == 1
        drained = observed.drain_new_candidates(after_sequence=action_watermark)
        assert [candidate.item_id for candidate in drained] == ["next"]

        prior_gate.set()
        await prior_finished.wait()
        await asyncio.sleep(0)
        assert observed.drain_new_candidates(after_sequence=action_watermark) == ()
        assert observed.drained_response_count_after(action_watermark) == 1


@pytest.mark.asyncio
async def test_successful_business_json_without_candidate_still_counts() -> None:
    page = EventPage()

    async with SellerErrorNetworkObserver(
        TitleErrorEvidenceExtractor()
    ).capture(page) as observed:
        await page.emit(
            "response",
            EventResponse(
                url="https://seller.ozon.ru/api/v1/errors",
                body={"items": []},
            ),
        )

    assert observed.observed_response_count == 1
    assert observed.drain_new_candidates() == ()


@pytest.mark.asyncio
async def test_list_page_identity_uses_all_product_identities_and_ignores_volatile_fields(
) -> None:
    page = EventPage()
    observer = SellerErrorNetworkObserver(TitleErrorEvidenceExtractor())
    products = [
        {"item_id": "101", "part_item": {"offer_id": "offer-101"}},
        {"item_id": 202, "part_item": {"offer_id": "offer-202"}},
    ]

    async with observer.capture(page) as observed:
        first_baseline = observed.arrival_watermark
        await page.emit(
            "response",
            EventResponse(
                url=(
                    "https://seller.ozon.ru/api/v1/products/list-by-filter"
                    "?cursor=volatile-secret"
                ),
                body={"cursor": "page-one", "total_items": 999, "products": products},
            ),
        )
        await asyncio.sleep(0)
        observed.drain_new_candidates()
        first = await observer.read(page, after_sequence=first_baseline)

        second_baseline = observed.arrival_watermark
        await page.emit(
            "response",
            EventResponse(
                url="https://seller.ozon.ru/api/v1/products/list-by-filter?__rr=2",
                body={
                    "cursor": "changed",
                    "total_items": 2,
                    "products": list(reversed(products)),
                },
            ),
        )
        await asyncio.sleep(0)
        observed.drain_new_candidates()
        second = await observer.read(page, after_sequence=second_baseline)

    assert first == second
    assert first.startswith("seller-list-products-sha256:")
    assert "101" not in first
    assert "offer-101" not in first
    assert "volatile" not in first
    with pytest.raises(RuntimeError, match="stable identity is unavailable"):
        await observer.read(page, after_sequence=0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "products",
    [
        [],
        [{"item_id": "101", "part_item": {}}],
        [
            {"item_id": "101", "part_item": {"offer_id": "offer-a"}},
            {"item_id": "101", "part_item": {"offer_id": "offer-b"}},
        ],
    ],
)
async def test_list_page_identity_fails_closed_on_missing_or_ambiguous_products(
    products: list[dict[str, object]],
) -> None:
    page = EventPage()
    observer = SellerErrorNetworkObserver(TitleErrorEvidenceExtractor())

    async with observer.capture(page) as observed:
        await page.emit(
            "response",
            EventResponse(
                url="https://seller.ozon.ru/api/v1/products/list-by-filter",
                body={"products": products},
            ),
        )
        await asyncio.sleep(0)
        observed.drain_new_candidates()
        with pytest.raises(RuntimeError, match="stable identity is unavailable"):
            await observer.read(page, after_sequence=0)


def test_page_identity_baseline_is_inclusive_and_accepts_consistent_responses() -> None:
    observed = ObservationBuffer()
    observed._mark_page_identity(0, "old-page")
    observed._mark_page_identity(1, "new-page")
    observed._mark_page_identity(2, "new-page")

    assert observed.consume_page_identity(after_sequence=1) == "new-page"
    with pytest.raises(RuntimeError, match="stable identity is unavailable"):
        observed.consume_page_identity(after_sequence=0)


def test_ambiguous_page_identities_are_consumed_when_rejected() -> None:
    observed = ObservationBuffer()
    observed._mark_page_identity(0, "page-a")
    observed._mark_page_identity(1, "page-b")

    with pytest.raises(RuntimeError, match="stable identity is unavailable"):
        observed.consume_page_identity(after_sequence=0)
    with pytest.raises(RuntimeError, match="stable identity is unavailable"):
        observed.consume_page_identity(after_sequence=0)


@pytest.mark.asyncio
async def test_extractor_limit_failure_is_safely_raised_at_capture_boundary() -> None:
    page = EventPage()
    secret = "raw-secret-payload"
    response = EventResponse(
        url="https://seller.ozon.ru/api/v1/errors?token=query-secret",
        headers={
            "content-type": "application/json",
            "authorization": "Bearer header-secret",
        },
        body={"outer": {"inner": {"password": secret}}},
    )

    with pytest.raises(SellerResponseObservationError) as caught:
        async with SellerErrorNetworkObserver(
            TitleErrorEvidenceExtractor(max_depth=1)
        ).capture(page) as observed:
            await page.emit("response", response)

    message = str(caught.value)
    assert "evidence extraction failed" in message
    for forbidden in (secret, "query-secret", "header-secret", "token=", "password"):
        assert forbidden not in message
        assert forbidden not in repr(vars(observed))


@pytest.mark.asyncio
async def test_missing_response_request_metadata_fails_closed_without_raw_error() -> None:
    page = EventPage()
    response = EventResponse(url="https://seller.ozon.ru/api/v1/errors")
    response.request = None  # type: ignore[assignment]

    with pytest.raises(SellerResponseObservationError) as caught:
        async with SellerErrorNetworkObserver(
            TitleErrorEvidenceExtractor()
        ).capture(page):
            await page.emit("response", response)

    assert str(caught.value) == (
        "seller response evidence extraction failed within safe limits"
    )
    assert "NoneType" not in str(caught.value)


@pytest.mark.asyncio
async def test_observer_retains_no_response_headers_query_or_raw_payload() -> None:
    page = EventPage()
    secret = "must-not-be-retained"
    observer = SellerErrorNetworkObserver(TitleErrorEvidenceExtractor())
    response = EventResponse(
        url=f"https://seller.ozon.ru/api/v1/errors?token={secret}",
        headers={
            "content-type": "application/json",
            "authorization": secret,
        },
        body={**title_error_payload(), "password": secret},
    )

    async with observer.capture(page) as observed:
        await page.emit("response", response)

    retained = repr((vars(observer), vars(observed)))
    assert secret not in retained
    assert "authorization" not in retained.casefold()
    assert "token=" not in retained.casefold()
    assert "EventResponse" not in retained


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"response_timeout_seconds": 0}, "response timeout"),
        ({"response_timeout_seconds": -1}, "response timeout"),
        ({"response_timeout_seconds": float("nan")}, "response timeout"),
        ({"response_timeout_seconds": float("inf")}, "response timeout"),
        ({"max_response_events": 0}, "maximum response events"),
        ({"max_response_events": -1}, "maximum response events"),
    ],
)
def test_observer_rejects_non_positive_lifecycle_limits(
    kwargs: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        SellerErrorNetworkObserver(TitleErrorEvidenceExtractor(), **kwargs)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_capture_times_out_and_cancels_never_finishing_response() -> None:
    page = EventPage()
    started = asyncio.Event()
    gate = asyncio.Event()
    finished = asyncio.Event()
    response = EventResponse(
        url="https://seller.ozon.ru/api/v1/errors",
        json_started=started,
        json_gate=gate,
        json_finished=finished,
    )

    with pytest.raises(SellerResponseObservationError) as caught:
        async with SellerErrorNetworkObserver(
            TitleErrorEvidenceExtractor(), response_timeout_seconds=0.01
        ).capture(page):
            await page.emit("response", response)
            await started.wait()

    assert str(caught.value) == (
        "seller response observation failed within safe limits"
    )
    assert response.json_cancelled is True
    assert finished.is_set()
    assert page.listeners["response"] == []


@pytest.mark.asyncio
async def test_capture_fails_safely_when_response_event_limit_is_exceeded() -> None:
    page = EventPage()
    observer = SellerErrorNetworkObserver(
        TitleErrorEvidenceExtractor(), max_response_events=2
    )

    with pytest.raises(SellerResponseObservationError) as caught:
        async with observer.capture(page) as observed:
            for item_id in ("one", "two", "secret-third"):
                await page.emit(
                    "response",
                    EventResponse(
                        url=(
                            "https://seller.ozon.ru/api/v1/errors"
                            f"?token={item_id}"
                        ),
                        body=title_error_payload(item_id),
                    ),
                )

    assert "secret-third" not in str(caught.value)
    assert observed.observed_response_count == 2
    assert [candidate.item_id for candidate in observed.drain_new_candidates()] == [
        "one",
        "two",
    ]
    assert observed.drain_new_candidates() == ()


@pytest.mark.asyncio
async def test_completed_response_tasks_are_drained_incrementally_before_exit() -> None:
    page = EventPage()
    observer = SellerErrorNetworkObserver(
        TitleErrorEvidenceExtractor(), response_timeout_seconds=0.001
    )

    async with observer.capture(page) as observed:
        for item_id in ("one", "two", "three"):
            await page.emit(
                "response",
                EventResponse(
                    url="https://seller.ozon.ru/api/v1/errors",
                    body=title_error_payload(item_id),
                ),
            )
        await asyncio.sleep(0)
        assert [
            candidate.item_id for candidate in observed.drain_new_candidates()
        ] == ["one", "two", "three"]

    assert observed.drain_new_candidates() == ()


@pytest.mark.asyncio
async def test_detach_error_still_waits_for_pending_response_and_preserves_drain() -> None:
    page = EventPage()
    detach_error = RuntimeError("detach failed")
    page.remove_error = detach_error
    started = asyncio.Event()
    gate = asyncio.Event()
    finished = asyncio.Event()
    response = EventResponse(
        url="https://seller.ozon.ru/api/v1/errors",
        body=title_error_payload("tail"),
        json_started=started,
        json_gate=gate,
        json_finished=finished,
    )

    async def release_response() -> None:
        await started.wait()
        await asyncio.sleep(0)
        gate.set()

    release_task = asyncio.create_task(release_response())
    with pytest.raises(RuntimeError) as caught:
        async with SellerErrorNetworkObserver(
            TitleErrorEvidenceExtractor(), response_timeout_seconds=0.1
        ).capture(page) as observed:
            await page.emit("response", response)

    await release_task
    assert caught.value is detach_error
    assert finished.is_set()
    assert [candidate.item_id for candidate in observed.drain_new_candidates()] == [
        "tail"
    ]


@pytest.mark.asyncio
async def test_failed_detach_leaves_stale_listener_inert() -> None:
    page = EventPage()
    page.remove_error = RuntimeError("detach failed before removal")
    page.remove_before_error = False
    observer = SellerErrorNetworkObserver(TitleErrorEvidenceExtractor())

    with pytest.raises(RuntimeError):
        async with observer.capture(page) as observed:
            await page.emit(
                "response",
                EventResponse(
                    url="https://seller.ozon.ru/api/v1/errors",
                    body=title_error_payload("captured"),
                ),
            )

    await page.emit(
        "response",
        EventResponse(
            url="https://seller.ozon.ru/api/v1/errors",
            body=title_error_payload("after-exit"),
        ),
    )
    assert observed.observed_response_count == 1
    assert [candidate.item_id for candidate in observed.drain_new_candidates()] == [
        "captured"
    ]


@pytest.mark.asyncio
async def test_listener_install_failure_clears_active_capture_for_retry() -> None:
    page = EventPage()
    install_error = RuntimeError("listener install failed")
    page.on_error = install_error
    observer = SellerErrorNetworkObserver(TitleErrorEvidenceExtractor())

    with pytest.raises(RuntimeError) as caught:
        async with observer.capture(page):
            pytest.fail("capture body must not run after listener install failure")

    assert caught.value is install_error
    assert caught.value.__notes__ == [
        "secondary seller response cleanup failure: KeyError"
    ]
    assert len(page.remove_calls) == 1
    page.on_error = None
    async with observer.capture(page):
        pass
    assert len(page.remove_calls) == 2


@pytest.mark.asyncio
async def test_listener_partial_install_failure_detaches_callback_and_allows_retry() -> None:
    page = EventPage()
    install_error = RuntimeError("listener failed after registration")
    page.on_error_after_add = install_error
    observer = SellerErrorNetworkObserver(TitleErrorEvidenceExtractor())

    with pytest.raises(RuntimeError) as caught:
        async with observer.capture(page):
            pytest.fail("capture body must not run after partial listener install")

    assert caught.value is install_error
    assert getattr(caught.value, "__notes__", []) == []
    assert page.listeners["response"] == []
    assert len(page.remove_calls) == 1
    page.on_error_after_add = None
    async with observer.capture(page):
        pass
    assert page.listeners["response"] == []


@pytest.mark.asyncio
async def test_body_error_outranks_detach_cleanup_and_allows_retry() -> None:
    page = EventPage()
    body_error = ValueError("body failed")
    page.remove_error = RuntimeError("detach failed")
    observer = SellerErrorNetworkObserver(TitleErrorEvidenceExtractor())

    with pytest.raises(ValueError) as caught:
        async with observer.capture(page):
            raise body_error

    assert caught.value is body_error
    assert caught.value.__notes__ == [
        "secondary seller response cleanup failure: RuntimeError"
    ]
    page.remove_error = None
    async with observer.capture(page):
        pass


@pytest.mark.asyncio
async def test_cancellation_outranks_detach_cleanup_and_clears_active_capture() -> None:
    page = EventPage()
    cancellation = asyncio.CancelledError("caller cancelled")
    page.remove_error = RuntimeError("detach failed")
    observer = SellerErrorNetworkObserver(TitleErrorEvidenceExtractor())

    with pytest.raises(asyncio.CancelledError) as caught:
        async with observer.capture(page):
            raise cancellation

    assert caught.value is cancellation
    assert caught.value.__notes__ == [
        "secondary seller response cleanup failure: RuntimeError"
    ]
    page.remove_error = None
    async with observer.capture(page):
        pass
