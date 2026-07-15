from typing import Any

import pytest

from ozon_repair.browser.rendered_products import (
    RenderedProductCollectionError,
    RenderedProductText,
    RenderedProductTextCollector,
)


class FakePage:
    def __init__(
        self,
        snapshots: list[dict[str, dict[str, str]]] | None = None,
        positions: list[dict[str, int]] | None = None,
    ) -> None:
        self.snapshots = snapshots or []
        self.positions = positions or []
        self.snapshot_index = 0
        self.position_index = 0
        self.scroll_steps: list[int] = []
        self.scroll_to_top_calls = 0
        self.waits: list[int] = []

    async def evaluate(self, script: str, argument: Any = None) -> Any:
        if argument is not None:
            index = min(self.snapshot_index, max(len(self.snapshots) - 1, 0))
            self.snapshot_index += 1
            return self.snapshots[index] if self.snapshots else {}
        if "scrollHeight" in script:
            index = min(self.position_index, max(len(self.positions) - 1, 0))
            self.position_index += 1
            return (
                self.positions[index]
                if self.positions
                else {"y": 0, "height": 1_000, "viewport": 500}
            )
        if "scrollBy" in script:
            self.scroll_steps.append(200)
            return None
        if "scrollTo" in script:
            self.scroll_to_top_calls += 1
            return None
        raise AssertionError(f"unexpected script: {script}")

    async def wait_for_timeout(self, milliseconds: int) -> None:
        self.waits.append(milliseconds)


def rendered(title: str, category: str) -> dict[str, str]:
    return {"current_name": title, "chinese_category": category}


@pytest.mark.asyncio
async def test_collector_scrolls_until_all_expected_offers_are_rendered() -> None:
    page = FakePage(
        snapshots=[
            {
                "offer-1": rendered("Название 1", "类目一"),
                "offer-2": rendered("Название 2", "类目二"),
            },
            {
                "offer-2": rendered("Название 2", "类目二"),
                "offer-3": rendered("Название 3", "类目三"),
            },
        ],
        positions=[{"y": 0, "height": 1_000, "viewport": 500}],
    )

    result = await RenderedProductTextCollector(page).collect(
        ["offer-1", "offer-2", "offer-3"]
    )

    assert result == {
        "offer-1": RenderedProductText("Название 1", "类目一"),
        "offer-2": RenderedProductText("Название 2", "类目二"),
        "offer-3": RenderedProductText("Название 3", "类目三"),
    }
    assert page.scroll_steps == [200]
    assert page.waits == [100]
    assert page.scroll_to_top_calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "offers",
    [[], [""], ["offer-1", "offer-1"], [f"offer-{index}" for index in range(101)]],
)
async def test_collector_rejects_invalid_expected_offers(offers: list[str]) -> None:
    page = FakePage()

    with pytest.raises(RenderedProductCollectionError):
        await RenderedProductTextCollector(page).collect(offers)

    assert page.scroll_to_top_calls == 1


@pytest.mark.asyncio
async def test_collector_fails_at_bottom_when_coverage_is_incomplete() -> None:
    page = FakePage(
        snapshots=[{"offer-1": rendered("Название 1", "类目一")}],
        positions=[{"y": 500, "height": 1_000, "viewport": 500}],
    )

    with pytest.raises(RenderedProductCollectionError, match="did not cover"):
        await RenderedProductTextCollector(page).collect(["offer-1", "offer-2"])

    assert page.scroll_to_top_calls == 2
    assert len(page.scroll_steps) == 5


@pytest.mark.asyncio
async def test_collector_rejects_conflicting_text_for_one_offer() -> None:
    page = FakePage(
        snapshots=[
            {"offer-1": rendered("Название 1", "类目一")},
            {
                "offer-1": rendered("Другое название", "类目一"),
                "offer-2": rendered("Название 2", "类目二"),
            },
        ]
    )

    with pytest.raises(RenderedProductCollectionError, match="conflicting"):
        await RenderedProductTextCollector(page).collect(["offer-1", "offer-2"])

    assert page.scroll_to_top_calls == 2


@pytest.mark.asyncio
async def test_collector_waits_for_ozon_to_replace_obfuscated_title() -> None:
    page = FakePage(
        snapshots=[
            {"offer-1": rendered("妙快忱我扯我扶扼抗忘攸", "藏蚔饜璃")},
            {"offer-1": rendered("Медицинская шина", "旅游配件")},
        ]
    )

    result = await RenderedProductTextCollector(page).collect(["offer-1"])

    assert result == {
        "offer-1": RenderedProductText("Медицинская шина", "旅游配件")
    }
    assert page.scroll_steps == []
    assert page.waits == [100]


@pytest.mark.asyncio
async def test_collector_fails_closed_when_title_stays_obfuscated() -> None:
    page = FakePage(
        snapshots=[{"offer-1": rendered("妙快忱我扯我扶扼抗忘攸", "藏蚔饜璃")}]
    )

    with pytest.raises(RenderedProductCollectionError, match="did not become Russian"):
        await RenderedProductTextCollector(page, max_pending_rounds=1).collect(
            ["offer-1"]
        )

    assert page.scroll_steps == []
    assert page.waits == [100]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_text",
    [rendered("", "类目一"), rendered("Название", "")],
)
async def test_collector_rejects_empty_rendered_fields(bad_text: dict[str, str]) -> None:
    page = FakePage(snapshots=[{"offer-1": bad_text}])

    with pytest.raises(RenderedProductCollectionError, match="empty"):
        await RenderedProductTextCollector(page).collect(["offer-1"])

    assert page.scroll_to_top_calls == 2
