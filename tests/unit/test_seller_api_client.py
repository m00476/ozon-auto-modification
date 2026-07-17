import json

import httpx
import pytest

from ozon_repair.seller_api.client import (
    SellerApiClient,
    SellerApiProtocolError,
    SellerApiResponseError,
    SellerApiTemporaryError,
)
from ozon_repair.seller_api.models import SellerApiCredentials


def credentials() -> SellerApiCredentials:
    return SellerApiCredentials(client_id="company-7", api_key="secret-7")


@pytest.mark.asyncio
async def test_client_calls_only_fixed_read_paths_with_internal_headers() -> None:
    requests: list[httpx.Request] = []
    responses = {
        "/v3/product/list": {"result": {"items": [], "last_id": ""}},
        "/v3/product/info/list": {"items": []},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=responses[request.url.path])

    client = SellerApiClient(credentials(), transport=httpx.MockTransport(handler))

    assert await client.list_products(limit=100, last_id="") == responses[
        "/v3/product/list"
    ]
    assert await client.info_products(("offer-1",)) == responses[
        "/v3/product/info/list"
    ]

    assert [request.url.host for request in requests] == [
        "api-seller.ozon.ru",
        "api-seller.ozon.ru",
    ]
    assert [request.url.path for request in requests] == [
        "/v3/product/list",
        "/v3/product/info/list",
    ]
    assert all(request.method == "POST" for request in requests)
    assert all(request.headers["Client-Id"] == "company-7" for request in requests)
    assert all(request.headers["Api-Key"] == "secret-7" for request in requests)
    assert json.loads(requests[0].content) == {
        "filter": {"visibility": "VALIDATION_STATE_FAIL"},
        "limit": 100,
    }
    assert json.loads(requests[1].content) == {"offer_id": ["offer-1"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_client_does_not_retry_permanent_http_errors(status: int) -> None:
    attempts = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(status, text="sensitive response body")

    client = SellerApiClient(credentials(), transport=httpx.MockTransport(handler))

    with pytest.raises(SellerApiResponseError) as captured:
        await client.list_products(limit=1, last_id="")

    assert attempts == 1
    assert "secret-7" not in str(captured.value)
    assert "sensitive response body" not in str(captured.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 502, 503, 504])
async def test_client_retries_temporary_http_errors_once(status: int) -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(status, headers={"Retry-After": "12"})
        return httpx.Response(200, json={"result": {"items": []}})

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    client = SellerApiClient(
        credentials(), transport=httpx.MockTransport(handler), sleep=sleep
    )

    assert await client.list_products(limit=1, last_id="") == {
        "result": {"items": []}
    }
    assert attempts == 2
    assert sleeps == [5.0]


@pytest.mark.asyncio
async def test_client_retries_timeout_once_then_raises_safe_error() -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("secret-7 timed out", request=request)

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    client = SellerApiClient(
        credentials(), transport=httpx.MockTransport(handler), sleep=sleep
    )

    with pytest.raises(SellerApiTemporaryError) as captured:
        await client.info_products(("offer-1",))

    assert attempts == 2
    assert sleeps == [0.0]
    assert "secret-7" not in str(captured.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not-json"),
        httpx.Response(200, json=[]),
    ],
)
async def test_client_rejects_non_object_json(response: httpx.Response) -> None:
    client = SellerApiClient(
        credentials(), transport=httpx.MockTransport(lambda _: response)
    )

    with pytest.raises(SellerApiProtocolError):
        await client.list_products(limit=1, last_id="")
