import asyncio
import re
from dataclasses import dataclass

import pytest

from ozon_repair.error_contract.models import ResponseCandidate
from ozon_repair.error_contract.page_reader import (
    ERROR_CONTAINER_SELECTOR,
    ERROR_ITEM_SELECTOR,
    PageEvidenceError,
    SellerPageEvidenceReader,
)


def candidate(
    *, item_id: str = "12345", offer_id: str = "offer-7", error_text: str = "名称错误"
) -> ResponseCandidate:
    return ResponseCandidate(
        item_id=item_id,
        offer_id=offer_id,
        error_text=error_text,
        response_method="GET",
        response_path="/api/items/12345/errors",
        response_field_path="result.errors[0].message",
    )


@dataclass
class Node:
    text: str = ""
    visible: bool = True


class FakeLocator:
    def __init__(self, page: "FakePage", name: str, nodes: list[Node]) -> None:
        self.page = page
        self.name = name
        self.nodes = nodes

    async def count(self) -> int:
        self.page.interactions.append(("count", self.name))
        return len(self.nodes)

    def nth(self, index: int) -> "FakeLocator":
        self.page.interactions.append(("nth", self.name, index))
        return FakeLocator(self.page, f"{self.name}[{index}]", [self.nodes[index]])

    async def is_visible(self, *, timeout: int) -> bool:
        self.page.interactions.append(("is_visible", self.name, timeout))
        return self.nodes[0].visible

    async def click(self, *, timeout: int) -> None:
        self.page.interactions.append(("click", self.name, timeout))
        if self.page.click_error is not None:
            raise self.page.click_error

    async def inner_text(self, *, timeout: int) -> str:
        self.page.interactions.append(("inner_text", self.name, timeout))
        return self.nodes[0].text

    def locator(self, selector: str) -> "FakeLocator":
        self.page.interactions.append(("locator", self.name, selector))
        if selector != ERROR_ITEM_SELECTOR:
            raise AssertionError(f"unexpected child selector: {selector}")
        return FakeLocator(self.page, "items", self.page.items)

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        if name in {"fill", "press", "select_option", "set_input_files", "evaluate"}:
            self.page.dangerous_calls.append(name)
            raise AssertionError(f"dangerous locator method called: {name}")
        raise AttributeError(name)


class FakePage:
    def __init__(
        self,
        *,
        url: str = "https://seller.ozon.ru/app/products/12345/edit/general-info",
        offers: list[Node] | None = None,
        disclosures: list[Node] | None = None,
        containers: list[Node] | None = None,
        items: list[Node] | None = None,
    ) -> None:
        self.url = url
        self.offers = [Node("offer-7")] if offers is None else offers
        self.disclosures = [Node("商品中的错误")] if disclosures is None else disclosures
        self.containers = [Node()] if containers is None else containers
        self.items = [Node("名称错误")] if items is None else items
        self.interactions: list[tuple[object, ...]] = []
        self.dangerous_calls: list[str] = []
        self.goto_error: BaseException | None = None
        self.click_error: BaseException | None = None

    async def goto(self, url: str, *, wait_until: str, timeout: int) -> None:
        self.interactions.append(("goto", url, wait_until, timeout))
        if self.goto_error is not None:
            raise self.goto_error

    def get_by_text(self, text, *, exact: bool = False) -> FakeLocator:  # type: ignore[no-untyped-def]
        if isinstance(text, str):
            self.interactions.append(("get_by_text", text, exact))
            return FakeLocator(self, "offer", self.offers)
        assert isinstance(text, re.Pattern)
        self.interactions.append(("get_by_text", "disclosure-pattern", exact))
        return FakeLocator(self, "disclosure", self.disclosures)

    def locator(self, selector: str) -> FakeLocator:
        self.interactions.append(("locator", selector))
        if selector == ERROR_CONTAINER_SELECTOR:
            return FakeLocator(self, "container", self.containers)
        raise AssertionError(f"unexpected selector: {selector}")

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        if name in {
            "fill",
            "press",
            "select_option",
            "set_input_files",
            "evaluate",
            "request",
            "route",
        }:
            self.dangerous_calls.append(name)
            raise AssertionError(f"dangerous page method called: {name}")
        raise AttributeError(name)


def test_reader_and_safe_error_are_public_package_api() -> None:
    from ozon_repair.error_contract import (  # noqa: PLC0415
        PageEvidenceError as PublicError,
    )
    from ozon_repair.error_contract import (  # noqa: PLC0415
        SellerPageEvidenceReader as PublicReader,
    )

    assert PublicError is PageEvidenceError
    assert PublicReader is SellerPageEvidenceReader


@pytest.mark.asyncio
async def test_reads_all_visible_errors_in_dom_order_normalized_and_deduplicated() -> None:
    page = FakePage(
        items=[
            Node("  名称\u3000错误  "),
            Node("更正"),
            Node("名称 错误"),
            Node("尺寸\n错误"),
            Node("隐藏错误", visible=False),
            Node("关闭"),
        ]
    )

    evidence = await SellerPageEvidenceReader().read(page, candidate())

    assert evidence.item_id == "12345"
    assert evidence.offer_id == "offer-7"
    assert evidence.visible_error_texts == ("名称 错误", "尺寸 错误")
    assert page.interactions[0] == (
        "goto",
        "https://seller.ozon.ru/app/products/12345/edit/general-info",
        "domcontentloaded",
        10_000,
    )
    assert [call[0] for call in page.interactions].count("click") == 1
    assert ("click", "disclosure[0]", 10_000) in page.interactions
    assert page.dangerous_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("error_text", ["名称错误", "页面没有这个候选文字"])
async def test_candidate_match_or_mismatch_does_not_filter_visible_errors(error_text: str) -> None:
    page = FakePage(items=[Node("名称错误"), Node("尺寸错误")])

    evidence = await SellerPageEvidenceReader().read(page, candidate(error_text=error_text))

    assert evidence.visible_error_texts == ("名称错误", "尺寸错误")


@pytest.mark.asyncio
async def test_no_visible_error_items_returns_empty_tuple() -> None:
    page = FakePage(
        items=[
            Node("更正"),
            Node("关闭"),
            Node("В карточке есть ошибки"),
            Node("Исправить"),
            Node("Закрыть"),
            Node("商品中的错误： 2"),
            Node("商品中的错误:3"),
            Node("商品中的错误   4"),
            Node("hidden", visible=False),
        ]
    )

    evidence = await SellerPageEvidenceReader().read(page, candidate())

    assert evidence.visible_error_texts == ()


@pytest.mark.asyncio
async def test_disclosure_prefix_with_business_error_content_is_not_filtered() -> None:
    page = FakePage(items=[Node("商品中的错误:2 名称包含禁用内容")])

    evidence = await SellerPageEvidenceReader().read(page, candidate())

    assert evidence.visible_error_texts == ("商品中的错误:2 名称包含禁用内容",)


@pytest.mark.asyncio
@pytest.mark.parametrize("item_id", ["", " ", "12/../../login", "１２３", "abc", "1?x=2"])
async def test_item_id_must_be_nonempty_ascii_digits(item_id: str) -> None:
    page = FakePage()

    with pytest.raises(PageEvidenceError, match="invalid product identity"):
        await SellerPageEvidenceReader().read(page, candidate(item_id=item_id))

    assert page.interactions == []


@pytest.mark.asyncio
async def test_non_string_item_id_is_safely_rejected() -> None:
    page = FakePage()
    invalid = candidate()
    object.__setattr__(invalid, "item_id", 123)

    with pytest.raises(PageEvidenceError, match="invalid product identity"):
        await SellerPageEvidenceReader().read(page, invalid)

    assert page.interactions == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://seller.ozon.ru/app/products/12345/edit/general-info",
        "https://evil.example/app/products/12345/edit/general-info",
        "https://seller.ozon.ru:444/app/products/12345/edit/general-info",
        "https://seller.ozon.ru/login",
        "https://seller.ozon.ru/app/products/999/edit/general-info",
        "https://seller.ozon.ru/app/products/12345/edit/prices",
    ],
)
async def test_redirect_origin_login_or_path_mismatch_fails_closed(url: str) -> None:
    with pytest.raises(PageEvidenceError, match="unexpected product page"):
        await SellerPageEvidenceReader().read(FakePage(url=url), candidate())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "offers", [[], [Node("offer-7"), Node("offer-7")], [Node("offer-7", visible=False)]]
)
async def test_offer_must_be_exactly_one_visible_match(offers: list[Node]) -> None:
    with pytest.raises(PageEvidenceError, match="offer identity is unavailable"):
        await SellerPageEvidenceReader().read(FakePage(offers=offers), candidate())


@pytest.mark.asyncio
async def test_one_visible_offer_and_one_hidden_duplicate_is_accepted() -> None:
    page = FakePage(offers=[Node("offer-7"), Node("offer-7", visible=False)])

    evidence = await SellerPageEvidenceReader().read(page, candidate())

    assert evidence.offer_id == "offer-7"


@pytest.mark.asyncio
async def test_two_visible_offer_matches_are_rejected() -> None:
    page = FakePage(offers=[Node("offer-7"), Node("offer-7")])

    with pytest.raises(PageEvidenceError, match="offer identity is unavailable"):
        await SellerPageEvidenceReader().read(page, candidate())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "disclosures",
    [[], [Node("商品中的错误"), Node("商品中的错误：2")], [Node("商品中的错误", visible=False)]],
)
async def test_disclosure_must_be_one_visible_match(disclosures: list[Node]) -> None:
    page = FakePage(disclosures=disclosures)

    with pytest.raises(PageEvidenceError, match="error disclosure is unavailable"):
        await SellerPageEvidenceReader().read(page, candidate())

    assert not any(call[0] == "click" for call in page.interactions)


@pytest.mark.asyncio
async def test_error_container_ambiguity_fails_closed() -> None:
    page = FakePage(containers=[Node(), Node()])

    with pytest.raises(PageEvidenceError, match="error container is unavailable"):
        await SellerPageEvidenceReader().read(page, candidate())


@pytest.mark.asyncio
async def test_timeout_is_safely_redacted() -> None:
    page = FakePage()
    page.goto_error = RuntimeError("secret-token and private page text")

    with pytest.raises(PageEvidenceError) as captured:
        await SellerPageEvidenceReader().read(page, candidate())

    assert str(captured.value) == "seller page evidence read failed"
    assert "secret" not in str(captured.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_point", ["goto", "click"])
async def test_lower_layer_page_evidence_error_is_safely_redacted(failure_point: str) -> None:
    page = FakePage()
    error = PageEvidenceError("secret-token and private page text")
    if failure_point == "goto":
        page.goto_error = error
    else:
        page.click_error = error

    with pytest.raises(PageEvidenceError) as captured:
        await SellerPageEvidenceReader().read(page, candidate())

    assert str(captured.value) == "seller page evidence read failed"
    assert "secret" not in str(captured.value)
    assert captured.value.__cause__ is None


@pytest.mark.asyncio
async def test_cancelled_error_propagates_unchanged() -> None:
    page = FakePage()
    cancelled = asyncio.CancelledError("cancel now")
    page.goto_error = cancelled

    with pytest.raises(asyncio.CancelledError) as captured:
        await SellerPageEvidenceReader().read(page, candidate())

    assert captured.value is cancelled


def test_constructor_rejects_nonpositive_timeout_and_untrusted_base_url() -> None:
    with pytest.raises(ValueError, match="timeout_ms"):
        SellerPageEvidenceReader(timeout_ms=0)
    with pytest.raises(ValueError, match="seller_base_url"):
        SellerPageEvidenceReader(seller_base_url="https://evil.example")
