"""Prove the active seller company from a page-generated request only."""

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

SELLER_ERROR_PRODUCTS_PAGE = "https://seller.ozon.ru/app/products/?filter=validation_state_fail"
_LIST_PATH = "/api/v1/products/list-by-filter"


class CompanyObservationFailed(RuntimeError):
    """The active seller company could not be proven from a page request."""


@dataclass(frozen=True)
class ListRequestCompanyObserver:
    timeout_ms: int = 30_000

    async def observe(self, page: Any) -> str:
        def matches(request: Any) -> bool:
            parsed = urlparse(str(request.url))
            return (
                request.method == "POST"
                and parsed.scheme == "https"
                and parsed.hostname == "seller.ozon.ru"
                and parsed.path == _LIST_PATH
            )

        try:
            async with page.expect_request(matches, timeout=self.timeout_ms) as pending:
                await page.goto(SELLER_ERROR_PRODUCTS_PAGE, wait_until="domcontentloaded")
            request = await pending.value
        except Exception as exc:
            raise CompanyObservationFailed("Ozon active company request was not observed") from exc

        body = request.post_data_json
        if not isinstance(body, dict) or not str(body.get("company_id") or ""):
            raise CompanyObservationFailed("Ozon active company request did not contain company_id")
        return str(body["company_id"])
