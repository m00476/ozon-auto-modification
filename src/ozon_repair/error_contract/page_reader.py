"""Read-only Seller page evidence for network-contract acceptance checks."""

import asyncio
import re
import unicodedata
from typing import Any
from urllib.parse import urlsplit

from ozon_repair.error_contract.models import PageErrorEvidence, ResponseCandidate

SELLER_HOST = "seller.ozon.ru"
SELLER_ORIGIN = f"https://{SELLER_HOST}"
PRODUCT_PATH_TEMPLATE = "/app/products/{item_id}/edit/general-info"
DISCLOSURE_TEXT_PATTERN = re.compile(
    r"^商品中的错误(?:\s*[:：]\s*\d*|\s*\d+)?\s*$"
)

# These selectors deliberately name only semantic overlays and explicit error widgets.
# They must never be widened to the page body as a fallback.
ERROR_CONTAINER_SELECTOR = ", ".join(
    (
        '[role="dialog"][aria-label*="error" i]',
        '[role="dialog"][aria-label*="ошиб" i]',
        '[role="dialog"][aria-label*="错误"]',
        '[role="dialog"][data-testid*="error" i]',
        '[role="tooltip"][data-testid*="error" i]',
        '[data-testid="product-errors"]',
        '[data-testid="errors-overlay"]',
        '[data-widget="product-errors"]',
        '[data-widget="errors-overlay"]',
    )
)
ERROR_ITEM_SELECTOR = ", ".join(
    (
        '[role="alert"]',
        '[role="listitem"]',
        '[data-testid="error-item"]',
        '[data-widget="error-item"]',
    )
)

_UI_CHROME_TEXTS = frozenset(
    {
        "卡片中有错误",
        "商品中的错误",
        "更正",
        "关闭",
        "В карточке есть ошибки",
        "Исправить",
        "Закрыть",
    }
)
_SAFE_CONTRACT_MESSAGES = {
    "invalid_product": "invalid product identity",
    "unexpected_product_page": "unexpected product page",
    "offer_unavailable": "offer identity is unavailable",
    "disclosure_unavailable": "error disclosure is unavailable",
    "container_unavailable": "error container is unavailable",
}


class _EvidenceContractViolation(RuntimeError):
    """Private marker carrying only a key into fixed public messages."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class PageEvidenceError(RuntimeError):
    """The Seller page could not provide trustworthy read-only evidence."""


class SellerPageEvidenceReader:
    """Open one exact product and read its visible Seller error overlay."""

    def __init__(
        self,
        *,
        seller_base_url: str = SELLER_ORIGIN,
        timeout_ms: int = 10_000,
    ) -> None:
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or timeout_ms <= 0:
            raise ValueError("timeout_ms must be a positive integer")
        if not self._is_seller_origin(seller_base_url):
            raise ValueError("seller_base_url must be the trusted Seller origin")
        self._seller_base_url = SELLER_ORIGIN
        self._timeout_ms = timeout_ms

    async def read(self, page: object, candidate: ResponseCandidate) -> PageErrorEvidence:
        """Return all visible error item text without mutating the page."""
        try:
            if not isinstance(candidate.item_id, str) or re.fullmatch(
                r"[0-9]+", candidate.item_id
            ) is None:
                raise _EvidenceContractViolation("invalid_product")
            return await self._read(page, candidate)
        except asyncio.CancelledError:
            raise
        except _EvidenceContractViolation as error:
            message = _SAFE_CONTRACT_MESSAGES.get(error.code)
            if message is None:
                raise PageEvidenceError("seller page evidence read failed") from None
            raise PageEvidenceError(message) from None
        except Exception:
            raise PageEvidenceError("seller page evidence read failed") from None

    async def _read(self, page: object, candidate: ResponseCandidate) -> PageErrorEvidence:
        browser_page = page  # Keep the public boundary structural and Playwright-agnostic.
        expected_path = PRODUCT_PATH_TEMPLATE.format(item_id=candidate.item_id)
        target_url = f"{self._seller_base_url}{expected_path}"
        await browser_page.goto(  # type: ignore[attr-defined]
            target_url,
            wait_until="domcontentloaded",
            timeout=self._timeout_ms,
        )

        if not self._is_exact_product_url(browser_page.url, expected_path):  # type: ignore[attr-defined]
            raise _EvidenceContractViolation("unexpected_product_page")

        offer = browser_page.get_by_text(candidate.offer_id, exact=True)  # type: ignore[attr-defined]
        visible_offers = await self._visible_nodes(offer)
        if len(visible_offers) != 1:
            raise _EvidenceContractViolation("offer_unavailable")

        disclosure = browser_page.get_by_text(DISCLOSURE_TEXT_PATTERN)  # type: ignore[attr-defined]
        visible_disclosures = await self._visible_nodes(disclosure)
        if len(visible_disclosures) != 1:
            raise _EvidenceContractViolation("disclosure_unavailable")
        await visible_disclosures[0].click(timeout=self._timeout_ms)

        containers = browser_page.locator(ERROR_CONTAINER_SELECTOR)  # type: ignore[attr-defined]
        visible_containers = await self._visible_nodes(containers)
        if len(visible_containers) != 1:
            raise _EvidenceContractViolation("container_unavailable")

        items = visible_containers[0].locator(ERROR_ITEM_SELECTOR)
        texts = await self._read_visible_texts(items)
        return PageErrorEvidence(
            item_id=candidate.item_id,
            offer_id=candidate.offer_id,
            visible_error_texts=texts,
        )

    async def _read_visible_texts(self, locator: Any) -> tuple[str, ...]:
        result: list[str] = []
        seen: set[str] = set()
        for index in range(await locator.count()):
            item = locator.nth(index)
            if not await item.is_visible(timeout=self._timeout_ms):
                continue
            text = self._normalize(await item.inner_text(timeout=self._timeout_ms))
            if not text or self._is_ui_chrome(text) or text in seen:
                continue
            seen.add(text)
            result.append(text)
        return tuple(result)

    async def _visible_nodes(self, locator: Any) -> list[Any]:
        visible: list[Any] = []
        for index in range(await locator.count()):
            node = locator.nth(index)
            if await node.is_visible(timeout=self._timeout_ms):
                visible.append(node)
        return visible

    @staticmethod
    def _normalize(text: str) -> str:
        return " ".join(unicodedata.normalize("NFKC", text).split())

    @staticmethod
    def _is_ui_chrome(text: str) -> bool:
        return text in _UI_CHROME_TEXTS or DISCLOSURE_TEXT_PATTERN.fullmatch(text) is not None

    @staticmethod
    def _is_seller_origin(url: str) -> bool:
        try:
            parsed = urlsplit(url)
            return (
                parsed.scheme == "https"
                and parsed.hostname == SELLER_HOST
                and parsed.port in (None, 443)
                and parsed.username is None
                and parsed.password is None
                and parsed.path in ("", "/")
                and not parsed.query
                and not parsed.fragment
            )
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _is_exact_product_url(url: str, expected_path: str) -> bool:
        try:
            parsed = urlsplit(url)
            return (
                parsed.scheme == "https"
                and parsed.hostname == SELLER_HOST
                and parsed.port in (None, 443)
                and parsed.username is None
                and parsed.password is None
                and parsed.path == expected_path
                and not parsed.query
                and not parsed.fragment
            )
        except (TypeError, ValueError):
            return False
