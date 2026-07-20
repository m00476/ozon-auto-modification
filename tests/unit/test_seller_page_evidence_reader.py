import asyncio
import re
import time
from dataclasses import dataclass, field

import pytest

from ozon_repair.error_contract.models import ResponseCandidate
from ozon_repair.error_contract.page_reader import (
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
    visible_after: int = 0
    attributes: dict[str, str] = field(default_factory=dict)
    visibility_checks: int = 0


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
        node = self.nodes[0]
        node.visibility_checks += 1
        return node.visible and node.visibility_checks > node.visible_after

    async def click(self, *, timeout: int) -> None:
        self.page.interactions.append(("click", self.name, timeout))
        if self.page.click_error is not None:
            raise self.page.click_error
        if self.name.startswith("disclosure"):
            self.page._clicked = True

    async def inner_text(self, *, timeout: int) -> str:
        self.page.interactions.append(("inner_text", self.name, timeout))
        return self.nodes[0].text

    async def get_attribute(self, name: str, *, timeout: int) -> str | None:
        self.page.interactions.append(("get_attribute", self.name, name, timeout))
        return self.nodes[0].attributes.get(name)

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
        urls: list[str] | None = None,
        url_after_click: str | None = None,
        offers: list[Node] | None = None,
        disclosures: list[Node] | None = None,
        containers: list[Node] | None = None,
        items: list[Node] | None = None,
    ) -> None:
        self._urls = [url] if urls is None else urls
        self._url_reads = 0
        self._url_after_click = url_after_click
        self._clicked = False
        self.offers = [Node("offer-7")] if offers is None else offers
        self.disclosures = (
            [Node("商品中的错误", attributes={"aria-controls": "error-panel"})]
            if disclosures is None
            else disclosures
        )
        self.containers = [Node()] if containers is None else containers
        self.items = [Node("名称错误")] if items is None else items
        self.interactions: list[tuple[object, ...]] = []
        self.dangerous_calls: list[str] = []
        self.goto_error: BaseException | None = None
        self.click_error: BaseException | None = None

    @property
    def url(self) -> str:
        if self._clicked and self._url_after_click is not None:
            return self._url_after_click
        index = min(self._url_reads, len(self._urls) - 1)
        self._url_reads += 1
        return self._urls[index]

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
        matches = [
            node
            for node in self.disclosures
            if text.search(" ".join(node.text.split())) is not None
        ]
        return FakeLocator(self, "disclosure", matches)

    def locator(self, selector: str) -> FakeLocator:
        self.interactions.append(("locator", selector))
        if selector == '[id="error-panel"]':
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
            Node("不要读取的控制文本", attributes={"role": "button"}),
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
    click_calls = [call for call in page.interactions if call[0] == "click"]
    assert len(click_calls) == 1
    assert click_calls[0][1] == "disclosure[0]"
    assert 0 < click_calls[0][2] <= 10_000
    assert [call[0] for call in page.interactions].count("goto") == 1
    assert set(call[0] for call in page.interactions) <= {
        "goto",
        "get_by_text",
        "count",
        "nth",
        "is_visible",
        "get_attribute",
        "click",
        "locator",
        "inner_text",
    }
    assert page.dangerous_calls == []


@pytest.mark.asyncio
async def test_waits_for_delayed_offer_disclosure_and_controlled_container() -> None:
    page = FakePage(
        offers=[Node("offer-7", visible_after=2)],
        disclosures=[
            Node(
                "商品中的错误:2",
                visible_after=2,
                attributes={"aria-controls": "error-panel"},
            )
        ],
        containers=[Node(visible_after=2)],
    )

    evidence = await SellerPageEvidenceReader(timeout_ms=500).read(page, candidate())

    assert evidence.visible_error_texts == ("名称错误",)
    assert page.offers[0].visibility_checks >= 3
    assert page.disclosures[0].visibility_checks >= 3
    assert page.containers[0].visibility_checks >= 3


@pytest.mark.asyncio
async def test_one_total_deadline_is_shared_across_all_wait_stages() -> None:
    page = FakePage(
        offers=[Node("offer-7", visible_after=3)],
        disclosures=[
            Node(
                "商品中的错误",
                visible_after=3,
                attributes={"aria-controls": "error-panel"},
            )
        ],
        containers=[Node(visible_after=8)],
    )
    started = time.monotonic()

    with pytest.raises(PageEvidenceError, match=r"error (disclosure|container) is unavailable"):
        await SellerPageEvidenceReader(timeout_ms=100).read(page, candidate())

    assert time.monotonic() - started < 0.25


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
async def test_similar_business_error_content_is_preserved() -> None:
    page = FakePage(items=[Node("关闭原因是商品名称错误"), Node("更正前请修复名称")])

    evidence = await SellerPageEvidenceReader().read(page, candidate())

    assert evidence.visible_error_texts == ("关闭原因是商品名称错误", "更正前请修复名称")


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
@pytest.mark.parametrize("offer_id", ["", "   ", "x" * 257, re.compile("offer"), None])
async def test_offer_id_must_be_a_reasonable_nonblank_string(offer_id: object) -> None:
    page = FakePage()
    invalid = candidate()
    object.__setattr__(invalid, "offer_id", offer_id)

    with pytest.raises(PageEvidenceError, match="invalid offer identity"):
        await SellerPageEvidenceReader().read(page, invalid)

    assert page.interactions == []


@pytest.mark.asyncio
async def test_offer_regex_metacharacters_are_an_exact_literal() -> None:
    offer_id = ".*[]()"
    page = FakePage(offers=[Node(offer_id)])

    evidence = await SellerPageEvidenceReader().read(page, candidate(offer_id=offer_id))

    assert evidence.offer_id == offer_id
    assert ("get_by_text", offer_id, True) in page.interactions


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "?__rr=1",
        "?draftId=ad854575-066f-48d7-96d0-354c7a9662cd",
        "?__rr=2&draftId=ad854575-066f-48d7-96d0-354c7a9662cd",
    ],
)
async def test_strict_product_query_allowlist_is_accepted(query: str) -> None:
    url = "https://seller.ozon.ru/app/products/12345/edit/general-info" + query

    evidence = await SellerPageEvidenceReader().read(FakePage(url=url), candidate())

    assert evidence.item_id == "12345"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://seller.ozon.ru/app/products/12345/edit/general-info",
        "https://evil.example/app/products/12345/edit/general-info",
        "https://user@seller.ozon.ru/app/products/12345/edit/general-info",
        "https://seller.ozon.ru:443/app/products/12345/edit/general-info",
        "https://seller.ozon.ru:444/app/products/12345/edit/general-info",
        "https://seller.ozon.ru/login",
        "https://seller.ozon.ru/app/products/999/edit/general-info",
        "https://seller.ozon.ru/app/products/12345/edit/prices",
        "https://seller.ozon.ru/app/products/12345/edit/general-info#fragment",
        "https://seller.ozon.ru/app/products/12345/edit/general-info?unknown=1",
        "https://seller.ozon.ru/app/products/12345/edit/general-info?__rr=1&__rr=2",
        "https://seller.ozon.ru/app/products/12345/edit/general-info?__rr=",
        "https://seller.ozon.ru/app/products/12345/edit/general-info?__rr=0",
        "https://seller.ozon.ru/app/products/12345/edit/general-info?__rr=01",
        "https://seller.ozon.ru/app/products/12345/edit/general-info?__rr=%31",
        "https://seller.ozon.ru/app/products/12345/edit/general-info?%5F%5Frr=1",
        "https://seller.ozon.ru/app/products/12345/edit/general-info?draftId=AD854575-066F-48D7-96D0-354C7A9662CD",
        "https://seller.ozon.ru/app/products/12345/edit/general-info?draftId=not-a-uuid",
        "https://seller.ozon.ru/app/products/12345/edit/general-info?draftId=ad854575-066f-48d7-96d0-354c7a9662cd&draftId=ad854575-066f-48d7-96d0-354c7a9662cd",
    ],
)
async def test_redirect_origin_login_or_path_mismatch_fails_closed(url: str) -> None:
    with pytest.raises(PageEvidenceError, match="unexpected product page"):
        await SellerPageEvidenceReader().read(FakePage(url=url), candidate())


@pytest.mark.asyncio
@pytest.mark.parametrize("safe_reads", [1, 2, 3])
async def test_spa_url_drift_at_each_security_checkpoint_fails_closed(safe_reads: int) -> None:
    expected = "https://seller.ozon.ru/app/products/12345/edit/general-info"
    page = FakePage(urls=[*([expected] * safe_reads), "https://seller.ozon.ru/login"])

    with pytest.raises(PageEvidenceError, match="unexpected product page"):
        await SellerPageEvidenceReader().read(page, candidate())

    assert [call[0] for call in page.interactions].count("goto") == 1


@pytest.mark.asyncio
async def test_click_url_drift_stops_before_any_container_or_item_read() -> None:
    page = FakePage(url_after_click="https://seller.ozon.ru/login")

    with pytest.raises(PageEvidenceError, match="unexpected product page"):
        await SellerPageEvidenceReader().read(page, candidate())

    assert [call for call in page.interactions if call[0] == "click"]
    assert not any(call[0] == "locator" for call in page.interactions)
    assert not any(
        call[0] == "inner_text" and str(call[1]).startswith("items")
        for call in page.interactions
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "offers", [[], [Node("offer-7"), Node("offer-7")], [Node("offer-7", visible=False)]]
)
async def test_offer_must_be_exactly_one_visible_match(offers: list[Node]) -> None:
    with pytest.raises(PageEvidenceError, match="offer identity is unavailable"):
        await SellerPageEvidenceReader(timeout_ms=50).read(
            FakePage(offers=offers), candidate()
        )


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
        await SellerPageEvidenceReader(timeout_ms=50).read(page, candidate())

    assert not any(call[0] == "click" for call in page.interactions)


@pytest.mark.asyncio
async def test_similar_business_text_does_not_make_exact_disclosure_ambiguous() -> None:
    page = FakePage(
        disclosures=[
            Node("商品中的错误:2", attributes={"aria-controls": "error-panel"}),
            Node("商品中的错误:2 名称包含禁用内容"),
        ]
    )

    evidence = await SellerPageEvidenceReader().read(page, candidate())

    assert evidence.visible_error_texts == ("名称错误",)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "attributes",
    [{}, {"aria-controls": "error-panel other"}, {"aria-describedby": "bad id"}],
)
async def test_disclosure_requires_one_safe_controlled_container_id(
    attributes: dict[str, str],
) -> None:
    page = FakePage(disclosures=[Node("商品中的错误", attributes=attributes)])

    with pytest.raises(PageEvidenceError, match="error container is unavailable"):
        await SellerPageEvidenceReader(timeout_ms=50).read(page, candidate())


@pytest.mark.asyncio
async def test_aria_describedby_help_text_cannot_bind_the_error_container() -> None:
    page = FakePage(
        disclosures=[Node("商品中的错误", attributes={"aria-describedby": "error-panel"})]
    )

    with pytest.raises(PageEvidenceError, match="error container is unavailable"):
        await SellerPageEvidenceReader().read(page, candidate())

    assert not any(call[0] == "locator" for call in page.interactions)


@pytest.mark.asyncio
async def test_unrelated_visible_error_dialog_is_never_queried_or_read() -> None:
    page = FakePage(items=[Node("受控容器错误")])
    page.unrelated_visible_dialog_text = "无关弹窗秘密"

    evidence = await SellerPageEvidenceReader().read(page, candidate())

    assert evidence.visible_error_texts == ("受控容器错误",)
    assert ("locator", '[id="error-panel"]') in page.interactions
    assert not any("dialog" in str(part) for call in page.interactions for part in call)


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
    assert captured.value.__context__ is None


@pytest.mark.asyncio
async def test_runtime_error_is_redacted_without_context_or_cause() -> None:
    page = FakePage()
    page.goto_error = RuntimeError("secret-token")

    with pytest.raises(PageEvidenceError) as captured:
        await SellerPageEvidenceReader().read(page, candidate())

    assert str(captured.value) == "seller page evidence read failed"
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None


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
