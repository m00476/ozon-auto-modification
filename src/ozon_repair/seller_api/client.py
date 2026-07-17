"""Allowlisted read-only client for the official Ozon Seller API."""

import asyncio
from collections.abc import Awaitable, Callable

import httpx

from ozon_repair.seller_api.models import SellerApiCredentials


class SellerApiResponseError(RuntimeError):
    """The official API rejected a request that must not be retried."""


class SellerApiTemporaryError(RuntimeError):
    """A retriable official API request still failed after one retry."""


class SellerApiProtocolError(RuntimeError):
    """The official API response did not match the required JSON boundary."""


class SellerApiClient:
    BASE_URL = "https://api-seller.ozon.ru"
    LIST_PATH = "/v3/product/list"
    INFO_PATH = "/v3/product/info/list"
    _RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})

    def __init__(
        self,
        credentials: SellerApiCredentials,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        timeout: float = 20.0,
    ) -> None:
        self._credentials = credentials
        self._transport = transport
        self._sleep = sleep
        self._timeout = timeout

    async def list_products(self, *, limit: int, last_id: str) -> dict[str, object]:
        body: dict[str, object] = {
            "filter": {"visibility": "VALIDATION_STATE_FAIL"},
            "limit": limit,
        }
        if last_id:
            body["last_id"] = last_id
        return await self._post(self.LIST_PATH, body)

    async def info_products(self, offer_ids: tuple[str, ...]) -> dict[str, object]:
        return await self._post(self.INFO_PATH, {"offer_id": list(offer_ids)})

    async def _post(self, path: str, body: dict[str, object]) -> dict[str, object]:
        headers = {
            "Client-Id": self._credentials.client_id,
            "Api-Key": self._credentials.api_key,
            "Content-Type": "application/json",
        }
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(
                    base_url=self.BASE_URL,
                    headers=headers,
                    timeout=self._timeout,
                    transport=self._transport,
                ) as client:
                    response = await client.post(path, json=body)
            except httpx.TimeoutException as error:
                if attempt == 0:
                    await self._sleep(0.0)
                    continue
                raise SellerApiTemporaryError(
                    f"Ozon Seller API {path} timed out after retry"
                ) from error
            except httpx.RequestError as error:
                raise SellerApiTemporaryError(
                    f"Ozon Seller API {path} request failed"
                ) from error

            if response.status_code in self._RETRYABLE_STATUSES:
                if attempt == 0:
                    await self._sleep(self._retry_delay(response))
                    continue
                raise SellerApiTemporaryError(
                    f"Ozon Seller API {path} returned HTTP {response.status_code} after retry"
                )
            if response.status_code >= 400:
                raise SellerApiResponseError(
                    f"Ozon Seller API {path} returned HTTP {response.status_code}"
                )
            try:
                payload = response.json()
            except ValueError as error:
                raise SellerApiProtocolError(
                    f"Ozon Seller API {path} returned invalid JSON"
                ) from error
            if not isinstance(payload, dict):
                raise SellerApiProtocolError(
                    f"Ozon Seller API {path} returned a non-object JSON response"
                )
            return payload
        raise AssertionError("unreachable Seller API retry state")

    @staticmethod
    def _retry_delay(response: httpx.Response) -> float:
        value = response.headers.get("Retry-After", "0")
        try:
            delay = float(value)
        except ValueError:
            return 0.0
        return min(max(delay, 0.0), 5.0)
