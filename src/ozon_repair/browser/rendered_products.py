"""Collect de-obfuscated product text from Ozon's rendered virtual list."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

_COLLECT_RENDERED_ROWS = r"""expectedOffers => {
    const expected = new Set(expectedOffers);
    const rows = {};
    for (const element of document.querySelectorAll('span')) {
        const offer = (element.textContent || '').trim();
        if (!expected.has(offer)) continue;
        let current = element;
        while (current && current !== document.body) {
            const lines = (current.innerText || '').split(/\n/)
                .map(line => line.trim()).filter(Boolean);
            const index = lines.indexOf(offer);
            if (index >= 0 && lines[index + 1] === 'SKU未创建' &&
                lines[index + 2] && lines[index + 3]) {
                rows[offer] = {
                    current_name: lines[index + 2],
                    chinese_category: lines[index + 3],
                };
                break;
            }
            current = current.parentElement;
        }
    }
    return rows;
}"""

_SCROLL_POSITION = """() => ({
    y: window.scrollY,
    height: document.documentElement.scrollHeight,
    viewport: window.innerHeight,
})"""


@dataclass(frozen=True)
class RenderedProductText:
    current_name: str
    chinese_category: str


class RenderedProductCollectionError(RuntimeError):
    """Raised when rendered text cannot cover the exact API product page."""


class RenderedProductTextCollector:
    """Harvest expected product text from a bounded virtualized Ozon list."""

    def __init__(
        self,
        page: Any,
        *,
        scroll_step: int = 200,
        wait_ms: int = 100,
        max_rounds: int = 200,
        max_stagnant_rounds: int = 5,
        max_pending_rounds: int = 20,
    ) -> None:
        self._page = page
        self._scroll_step = scroll_step
        self._wait_ms = wait_ms
        self._max_rounds = max_rounds
        self._max_stagnant_rounds = max_stagnant_rounds
        self._max_pending_rounds = max_pending_rounds

    async def collect(
        self, expected_offer_ids: Sequence[str]
    ) -> dict[str, RenderedProductText]:
        try:
            expected = self._validated_offers(expected_offer_ids)
            await self._page.evaluate("window.scrollTo(0, 0)")
            collected: dict[str, RenderedProductText] = {}
            stagnant_rounds = 0
            pending_rounds = 0
            for _ in range(self._max_rounds):
                before = len(collected)
                snapshot = await self._page.evaluate(
                    _COLLECT_RENDERED_ROWS, sorted(expected)
                )
                pending = self._merge_snapshot(collected, snapshot, expected)
                if set(collected) == expected:
                    return collected
                if pending:
                    pending_rounds += 1
                    if pending_rounds > self._max_pending_rounds:
                        raise RenderedProductCollectionError(
                            "rendered Ozon titles did not become Russian"
                        )
                    await self._page.wait_for_timeout(self._wait_ms)
                    continue
                pending_rounds = 0
                stagnant_rounds = (
                    stagnant_rounds + 1 if len(collected) == before else 0
                )
                position = await self._page.evaluate(_SCROLL_POSITION)
                at_bottom = (
                    int(position["y"]) + int(position["viewport"])
                    >= int(position["height"]) - 2
                )
                if at_bottom and stagnant_rounds >= self._max_stagnant_rounds:
                    break
                await self._page.evaluate(f"window.scrollBy(0, {self._scroll_step})")
                await self._page.wait_for_timeout(self._wait_ms)
            raise RenderedProductCollectionError(
                "rendered Ozon products did not cover the API page"
            )
        finally:
            await self._page.evaluate("window.scrollTo(0, 0)")

    @staticmethod
    def _validated_offers(expected_offer_ids: Sequence[str]) -> set[str]:
        offers = [str(offer).strip() for offer in expected_offer_ids]
        if not 1 <= len(offers) <= 100:
            raise RenderedProductCollectionError(
                "rendered Ozon collection requires 1 to 100 offers"
            )
        if any(not offer for offer in offers) or len(set(offers)) != len(offers):
            raise RenderedProductCollectionError(
                "rendered Ozon collection requires unique non-empty offers"
            )
        return set(offers)

    @staticmethod
    def _merge_snapshot(
        collected: dict[str, RenderedProductText],
        snapshot: object,
        expected: set[str],
    ) -> int:
        if not isinstance(snapshot, Mapping):
            raise RenderedProductCollectionError("rendered Ozon rows were not readable")
        pending = 0
        for raw_offer, raw_text in snapshot.items():
            offer = str(raw_offer)
            if offer not in expected or not isinstance(raw_text, Mapping):
                raise RenderedProductCollectionError("rendered Ozon rows were not readable")
            text = RenderedProductText(
                current_name=str(raw_text.get("current_name") or "").strip(),
                chinese_category=str(raw_text.get("chinese_category") or "").strip(),
            )
            if not text.current_name or not text.chinese_category:
                raise RenderedProductCollectionError(
                    "rendered Ozon product text contained an empty field"
                )
            if not any("\u0400" <= char <= "\u04ff" for char in text.current_name):
                pending += 1
                continue
            previous = collected.get(offer)
            if previous is not None and previous != text:
                raise RenderedProductCollectionError(
                    "rendered Ozon product text contained conflicting values"
                )
            collected[offer] = text
        return pending
