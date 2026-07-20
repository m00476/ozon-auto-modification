import asyncio
import inspect
from dataclasses import dataclass, field

import pytest

from ozon_repair.error_contract.extractor import TitleErrorEvidenceExtractor
from ozon_repair.error_contract.observer import (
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

    async def json(self) -> object:
        if self.json_started is not None:
            self.json_started.set()
        if self.json_gate is not None:
            await self.json_gate.wait()
        if self.json_error is not None:
            raise self.json_error
        return self.body


class EventPage:
    def __init__(self) -> None:
        self.listeners: dict[str, list[object]] = {}
        self.remove_calls: list[tuple[str, object]] = []

    def on(self, event: str, callback: object) -> None:
        self.listeners.setdefault(event, []).append(callback)

    def remove_listener(self, event: str, callback: object) -> None:
        self.remove_calls.append((event, callback))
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
