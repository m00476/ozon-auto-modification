"""Same-origin Ozon API transport that leaves authentication in the browser."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlparse


class OzonTransportError(RuntimeError):
    """Base class for classified Ozon transport failures."""


class AuthenticationRequired(OzonTransportError):
    """The authenticated browser session is no longer valid."""


class RateLimited(OzonTransportError):
    """Ozon asked the client to slow down."""


class ServerUnavailable(OzonTransportError):
    """Ozon returned a server-side failure."""


class SameOriginRequired(OzonTransportError):
    """Requests must originate from an authenticated seller.ozon.ru page."""


@dataclass(frozen=True)
class OzonResponse:
    status: int
    payload: dict[str, Any]


class OzonTransport(Protocol):
    async def post_list_by_filter(
        self, body: Mapping[str, Any], *, company_id: str
    ) -> OzonResponse:
        """Send a product-list request in the target shop context."""


class PageFetchTransport:
    """Issue API requests from Playwright's authenticated page context."""

    _LIST_BY_FILTER_PATH = "/api/v1/products/list-by-filter"

    def __init__(self, page: Any) -> None:
        self._page = page

    async def post_list_by_filter(
        self, body: Mapping[str, Any], *, company_id: str
    ) -> OzonResponse:
        self._verify_same_origin()
        result = await self._page.evaluate(
            """async ({body, companyId, path}) => {
                const response = await fetch(path, {
                    method: "POST",
                    credentials: "same-origin",
                    headers: {
                        "content-type": "application/json",
                        "x-o3-company-id": companyId,
                    },
                    body: JSON.stringify(body),
                });
                let json = {};
                try {
                    json = await response.json();
                } catch (_) {
                    json = {};
                }
                return {status: response.status, json};
            }""",
            {"body": dict(body), "companyId": company_id, "path": self._LIST_BY_FILTER_PATH},
        )
        response = OzonResponse(
            status=int(result["status"]),
            payload=dict(result.get("json") or {}),
        )
        self._raise_for_status(response.status)
        return response

    def _verify_same_origin(self) -> None:
        parsed = urlparse(str(self._page.url))
        if parsed.scheme != "https" or parsed.netloc != "seller.ozon.ru":
            raise SameOriginRequired("Ozon API scans require an authenticated seller.ozon.ru page")

    @staticmethod
    def _raise_for_status(status: int) -> None:
        if status in {401, 403}:
            raise AuthenticationRequired("Ozon authentication is required")
        if status == 429:
            raise RateLimited("Ozon rate limit reached")
        if 500 <= status <= 599:
            raise ServerUnavailable("Ozon server is unavailable")
