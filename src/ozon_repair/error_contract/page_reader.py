"""Read-only Seller page evidence for network-contract acceptance checks."""

import asyncio
import json
import math
import re
import time
import unicodedata
from typing import Any
from urllib.parse import urlsplit

from ozon_repair.error_contract.models import PageErrorEvidence, ResponseCandidate

SELLER_HOST = "seller.ozon.ru"
SELLER_ORIGIN = f"https://{SELLER_HOST}"
PRODUCT_PATH_TEMPLATE = "/app/products/{item_id}/edit/general-info"
DISCLOSURE_TEXT_PATTERN = re.compile(
    r"^\s*商品中的错误(?:\s*[:：]\s*\d*|\s*\d+)?\s*$"
)

_NON_CONTROL_TAGS = ":not(button):not(a):not(input):not(select):not(textarea):not(option)"
ERROR_ITEM_SELECTOR = ", ".join(
    (
        f'[role="alert"]{_NON_CONTROL_TAGS}',
        f'[role="listitem"]{_NON_CONTROL_TAGS}',
    )
)
_SAFE_ELEMENT_ID = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,127}")
_POSITIVE_RR = re.compile(r"[1-9][0-9]*")
_CANONICAL_DRAFT_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
_CONTROL_ROLES = frozenset(
    {"button", "link", "menuitem", "option", "checkbox", "radio", "switch", "textbox", "combobox"}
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
    "invalid_offer": "invalid offer identity",
    "unexpected_product_page": "unexpected product page",
    "offer_unavailable": "offer identity is unavailable",
    "disclosure_unavailable": "error disclosure is unavailable",
    "container_unavailable": "error container is unavailable",
    "deadline": "seller page evidence read failed",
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
        safe_error: str | None = None
        try:
            if not isinstance(candidate.item_id, str) or re.fullmatch(
                r"[0-9]+", candidate.item_id
            ) is None:
                raise _EvidenceContractViolation("invalid_product")
            if (
                not isinstance(candidate.offer_id, str)
                or not candidate.offer_id.strip()
                or len(candidate.offer_id) > 256
            ):
                raise _EvidenceContractViolation("invalid_offer")
            deadline = time.monotonic() + self._timeout_ms / 1000
            return await self._read(page, candidate, deadline)
        except asyncio.CancelledError:
            raise
        except _EvidenceContractViolation as error:
            safe_error = _SAFE_CONTRACT_MESSAGES.get(
                error.code, "seller page evidence read failed"
            )
        except Exception:
            safe_error = "seller page evidence read failed"
        raise PageEvidenceError(safe_error) from None

    async def _read(
        self,
        page: object,
        candidate: ResponseCandidate,
        deadline: float,
    ) -> PageErrorEvidence:
        browser_page = page  # Keep the public boundary structural and Playwright-agnostic.
        expected_path = PRODUCT_PATH_TEMPLATE.format(item_id=candidate.item_id)
        target_url = f"{self._seller_base_url}{expected_path}"
        await browser_page.goto(  # type: ignore[attr-defined]
            target_url,
            wait_until="domcontentloaded",
            timeout=self._remaining_ms(deadline),
        )

        if not self._is_exact_product_url(browser_page.url, expected_path):  # type: ignore[attr-defined]
            raise _EvidenceContractViolation("unexpected_product_page")

        offer = browser_page.get_by_text(candidate.offer_id, exact=True)  # type: ignore[attr-defined]
        visible_offers = await self._wait_for_visible_nodes(
            offer, deadline, "offer_unavailable"
        )
        if len(visible_offers) != 1:
            raise _EvidenceContractViolation("offer_unavailable")
        self._verify_product_url(browser_page, expected_path)

        disclosure = browser_page.get_by_text(DISCLOSURE_TEXT_PATTERN)  # type: ignore[attr-defined]
        visible_disclosures = await self._wait_for_visible_nodes(
            disclosure, deadline, "disclosure_unavailable"
        )
        if len(visible_disclosures) != 1:
            raise _EvidenceContractViolation("disclosure_unavailable")
        unique_disclosure = visible_disclosures[0]
        disclosure_text = self._normalize(
            await unique_disclosure.inner_text(timeout=self._remaining_ms(deadline))
        )
        if DISCLOSURE_TEXT_PATTERN.fullmatch(disclosure_text) is None:
            raise _EvidenceContractViolation("disclosure_unavailable")
        controlled_id = await self._controlled_id(unique_disclosure, deadline)
        self._verify_product_url(browser_page, expected_path)
        await unique_disclosure.click(timeout=self._remaining_ms(deadline))
        self._verify_product_url(browser_page, expected_path)

        container_selector = f"[id={json.dumps(controlled_id)}]"
        containers = browser_page.locator(container_selector)  # type: ignore[attr-defined]
        visible_containers = await self._wait_for_visible_nodes(
            containers, deadline, "container_unavailable"
        )
        if len(visible_containers) != 1:
            raise _EvidenceContractViolation("container_unavailable")

        items = visible_containers[0].locator(ERROR_ITEM_SELECTOR)
        texts = await self._read_visible_texts(items, deadline)
        self._verify_product_url(browser_page, expected_path)
        return PageErrorEvidence(
            item_id=candidate.item_id,
            offer_id=candidate.offer_id,
            visible_error_texts=texts,
        )

    async def _read_visible_texts(self, locator: Any, deadline: float) -> tuple[str, ...]:
        result: list[str] = []
        seen: set[str] = set()
        for index in range(await locator.count()):
            item = locator.nth(index)
            if not await item.is_visible(timeout=self._remaining_ms(deadline)):
                continue
            role = await item.get_attribute("role", timeout=self._remaining_ms(deadline))
            if role is not None and role.casefold() in _CONTROL_ROLES:
                continue
            text = self._normalize(
                await item.inner_text(timeout=self._remaining_ms(deadline))
            )
            if not text or self._is_ui_chrome(text) or text in seen:
                continue
            seen.add(text)
            result.append(text)
        return tuple(result)

    async def _wait_for_visible_nodes(
        self,
        locator: Any,
        deadline: float,
        unavailable_code: str,
    ) -> list[Any]:
        while True:
            try:
                visible = await self._visible_nodes(locator, deadline)
            except _EvidenceContractViolation:
                raise _EvidenceContractViolation(unavailable_code) from None
            if visible:
                return visible
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _EvidenceContractViolation(unavailable_code)
            await asyncio.sleep(min(0.01, remaining))

    def _remaining_ms(self, deadline: float) -> int:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _EvidenceContractViolation("deadline")
        return max(1, math.ceil(remaining * 1000))

    async def _visible_nodes(self, locator: Any, deadline: float) -> list[Any]:
        visible: list[Any] = []
        for index in range(await locator.count()):
            node = locator.nth(index)
            if await node.is_visible(timeout=self._remaining_ms(deadline)):
                visible.append(node)
        return visible

    async def _controlled_id(self, disclosure: Any, deadline: float) -> str:
        value = await disclosure.get_attribute(
            "aria-controls", timeout=self._remaining_ms(deadline)
        )
        controlled_id = value.strip() if value is not None else ""
        if _SAFE_ELEMENT_ID.fullmatch(controlled_id) is None:
            raise _EvidenceContractViolation("container_unavailable")
        return controlled_id

    @classmethod
    def _verify_product_url(cls, page: Any, expected_path: str) -> None:
        if not cls._is_exact_product_url(page.url, expected_path):
            raise _EvidenceContractViolation("unexpected_product_page")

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
                and parsed.netloc == SELLER_HOST
                and parsed.username is None
                and parsed.password is None
                and parsed.path == expected_path
                and SellerPageEvidenceReader._is_safe_product_query(parsed.query)
                and not parsed.fragment
            )
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _is_safe_product_query(query: str) -> bool:
        if not query:
            return True
        seen: set[str] = set()
        for pair in query.split("&"):
            if pair.count("=") != 1:
                return False
            key, value = pair.split("=", 1)
            if key in seen:
                return False
            seen.add(key)
            if key == "__rr":
                if _POSITIVE_RR.fullmatch(value) is None:
                    return False
            elif key == "draftId":
                if _CANONICAL_DRAFT_ID.fullmatch(value) is None:
                    return False
            else:
                return False
        return True
