import asyncio
import inspect
import json
from dataclasses import dataclass

import pytest

from ozon_repair.repair.contract_observer import RealContractObserver


@dataclass
class EventRequest:
    method: str
    url: str
    headers: dict[str, str]
    post_data_json: object
    failure: str | None = None


@dataclass
class EventResponse:
    request: EventRequest
    url: str
    status: int
    body: object
    started: asyncio.Event | None = None
    release: asyncio.Event | None = None

    async def json(self) -> object:
        if self.started is not None:
            self.started.set()
        if self.release is not None:
            await self.release.wait()
        return self.body


class EventPage:
    def __init__(self) -> None:
        self.listeners: dict[str, list[object]] = {}
        self.route_calls: list[object] = []

    def on(self, event: str, callback: object) -> None:
        self.listeners.setdefault(event, []).append(callback)

    def remove_listener(self, event: str, callback: object) -> None:
        self.listeners[event].remove(callback)

    def listener_count(self) -> int:
        return sum(len(callbacks) for callbacks in self.listeners.values())

    async def emit(self, event: str, value: object) -> None:
        for callback in tuple(self.listeners.get(event, ())):
            result = callback(value)  # type: ignore[operator]
            if inspect.isawaitable(result):
                await result


@pytest.mark.asyncio
async def test_observer_records_order_shape_and_title_path_without_secrets() -> None:
    page = EventPage()
    observer = RealContractObserver(page, expected_origin="https://seller.ozon.ru")
    request = EventRequest(
        method="POST",
        url="https://seller.ozon.ru/api/v1/item/update?token=forbidden",
        headers={
            "content-type": "application/json",
            "x-o3-company-id": "3510821",
            "cookie": "secret-cookie",
            "authorization": "Bearer secret-auth",
        },
        post_data_json={
            "item_id": "5481494754",
            "name": "Пеналы",
            "csrf_token": "secret-csrf",
        },
    )

    async with observer.observe() as sample:
        await page.emit("request", request)
        await page.emit(
            "response",
            EventResponse(
                request=request,
                url="https://seller.ozon.ru/api/v1/item/update?token=forbidden",
                status=200,
                body=[{"item_id": "5481494754"}],
            ),
        )

    evidence = sample.to_evidence()
    events = evidence["events"]
    assert isinstance(events, list)
    assert events[0] == {
        "sequence": 1,
        "kind": "request",
        "method": "POST",
        "path": "/api/v1/item/update",
        "status": None,
        "safe_headers": {
            "content-type": "application/json",
            "x-o3-company-id": "3510821",
        },
        "payload_kind": "object",
        "payload_keys": ["item_id", "name"],
        "title_paths": ["name"],
        "item_ids": ["5481494754"],
    }
    assert events[1]["kind"] == "response"
    assert events[1]["status"] == 200
    assert events[1]["item_ids"] == ["5481494754"]
    rendered = json.dumps(evidence, ensure_ascii=False).casefold()
    for forbidden in (
        "forbidden",
        "secret-cookie",
        "secret-auth",
        "secret-csrf",
        "csrf",
        "authorization",
        "cookie",
    ):
        assert forbidden not in rendered


@pytest.mark.asyncio
async def test_observer_is_passive_ignores_foreign_origin_and_detaches() -> None:
    page = EventPage()
    observer = RealContractObserver(page)
    foreign = EventRequest(
        method="POST",
        url="https://metrics.example/collect",
        headers={},
        post_data_json={"name": "Пеналы"},
    )

    async with observer.observe() as sample:
        await page.emit("request", foreign)
        assert page.route_calls == []

    assert sample.to_evidence() == {"events": []}
    assert page.listener_count() == 0
    assert page.route_calls == []


@pytest.mark.asyncio
async def test_observer_finds_title_inside_serialized_values_and_records_failure() -> None:
    page = EventPage()
    observer = RealContractObserver(page)
    request = EventRequest(
        method="POST",
        url="https://seller.ozon.ru/api/draft_storage/update",
        headers={"content-type": "application/json"},
        post_data_json={
            "data": {
                "values": json.dumps(
                    {"name": "Пеналы", "itemId": "5481494754"},
                    ensure_ascii=False,
                )
            }
        },
        failure="net::ERR_CONNECTION_RESET",
    )

    async with observer.observe() as sample:
        await page.emit("request", request)
        await page.emit("requestfailed", request)

    events = sample.to_evidence()["events"]
    assert events[0]["title_paths"] == ["data.values.$json.name"]
    assert events[0]["item_ids"] == ["5481494754"]
    assert events[1]["kind"] == "request_failed"
    assert events[1]["path"] == "/api/draft_storage/update"


@pytest.mark.asyncio
async def test_observer_marks_malformed_or_non_object_payload_without_leaking_it() -> None:
    page = EventPage()
    observer = RealContractObserver(page)
    request = EventRequest(
        method="POST",
        url="https://seller.ozon.ru/api/draft_storage/update",
        headers={},
        post_data_json="not-json-secret",
    )

    async with observer.observe() as sample:
        await page.emit("request", request)

    event = sample.to_evidence()["events"][0]
    assert event["payload_kind"] == "unparsed"
    assert event["payload_keys"] == []
    assert "not-json-secret" not in json.dumps(event)


@pytest.mark.asyncio
async def test_observer_drains_pending_response_tasks_before_detaching() -> None:
    page = EventPage()
    observer = RealContractObserver(page)
    request = EventRequest(
        method="POST",
        url="https://seller.ozon.ru/api/v1/item/update",
        headers={},
        post_data_json={"item_id": "5481494754", "name": "candidate"},
    )
    started = asyncio.Event()
    release = asyncio.Event()
    response = EventResponse(
        request=request,
        url=request.url,
        status=200,
        body={"item_id": "5481494754"},
        started=started,
        release=release,
    )
    externally_owned_task: asyncio.Task[object] | None = None

    async def release_later() -> None:
        await asyncio.sleep(0.02)
        release.set()

    release_task: asyncio.Task[None] | None = None
    try:
        async with observer.observe() as sample:
            callback = page.listeners["response"][0]
            result = callback(response)  # type: ignore[operator]
            if inspect.isawaitable(result):
                externally_owned_task = asyncio.create_task(result)
            await asyncio.wait_for(started.wait(), timeout=0.2)
            release_task = asyncio.create_task(release_later())

        events = sample.to_evidence()["events"]
        assert events[0]["kind"] == "response"
        assert events[0]["status"] == 200
        assert page.listener_count() == 0
    finally:
        release.set()
        if release_task is not None:
            await release_task
        if externally_owned_task is not None:
            await externally_owned_task
